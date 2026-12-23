# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Preprocessing throughput and model-boundary benchmark harness."""

from __future__ import annotations

import json
import logging
import statistics
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import torch
from getidata.export_import import import_dataset
from getidata.fields import Subset
from kornia import augmentation as kornia_aug
from tests.benchmarks.rss import PeakRSSSampler
from torch.utils.data import DataLoader

from getitune.backend.ultralytics.data.collate import instance_seg_collate_fn
from getitune.config.data import SubsetConfig, TileConfig
from getitune.data.augmentation.pipeline import GPUAugmentationPipeline
from getitune.data.augmentation.task_keys import DATA_KEYS_BY_TASK
from getitune.data.dataset.tile import TileDatasetFactory
from getitune.data.entity.polygons import pad_polygons
from getitune.data.entity.rasterization import rasterize, rasterize_crop
from getitune.data.entity.sample import SampleBatch
from getitune.data.factory import DatasetFactory
from getitune.data.utils.structures.mask.mask_util import RLEMasks
from getitune.types import TaskType
from getitune.utils.device import is_xpu_available

AugmentationProfile = Literal["minimal", "crop_zoom", "mosaic"]

logger = logging.getLogger(__name__)


def sync_device(device: str | torch.device | None = None) -> None:
    """Block until queued accelerator work finishes."""
    dev = str(device) if device is not None else ""
    if dev.startswith("cuda") or (not dev and torch.cuda.is_available()):
        torch.cuda.synchronize()
    elif dev.startswith("xpu") or (not dev and is_xpu_available()):
        torch.xpu.synchronize()
    elif dev.startswith("mps") or (not dev and torch.backends.mps.is_available()):
        torch.mps.synchronize()


def _default_accel_device() -> str:
    """Select CUDA or XPU when available, otherwise CPU (MPS is avoided for Kornia float64 ops)."""
    if torch.cuda.is_available():
        return "cuda"
    if is_xpu_available():
        return "xpu"
    return "cpu"


def model_boundary_devices() -> list[str]:
    """Return devices to benchmark for model-boundary rasterization (always CPU, plus CUDA/XPU when present)."""
    accel = _default_accel_device()
    return ["cpu", accel] if accel != "cpu" else ["cpu"]


def _reset_peak_vram(device: str) -> None:
    """Reset accelerator peak-memory counters if running on CUDA or XPU."""
    if device.startswith("cuda"):
        torch.cuda.reset_peak_memory_stats()
    elif device.startswith("xpu"):
        torch.xpu.reset_peak_memory_stats()


def _peak_vram_mb(device: str) -> float | None:
    """Read peak allocated accelerator memory in MiB, or ``None`` on CPU."""
    if device.startswith("cuda"):
        return round(torch.cuda.max_memory_allocated() / 2**20, 2)
    if device.startswith("xpu"):
        return round(torch.xpu.max_memory_allocated() / 2**20, 2)
    return None


def _build_gpu_aug_pipeline(device: str) -> GPUAugmentationPipeline:
    """Build a deterministic Kornia geometric + intensity pipeline for instance segmentation."""
    return GPUAugmentationPipeline(
        augmentations=[
            kornia_aug.RandomHorizontalFlip(p=1.0),
            kornia_aug.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
        ],
        data_keys=["input", *DATA_KEYS_BY_TASK[TaskType.INSTANCE_SEGMENTATION]],
    ).to(device)


@dataclass
class RunResult:
    """Outcome of one preprocessing DataLoader run."""

    task: str
    annotation_format: str
    profile: str
    num_workers: int
    batch_size: int
    measured_batches: int
    total_batches: int
    num_samples: int
    wall_s: float
    samples_per_s: float
    peak_worker_rss_mb: float


def _cpu_augmentations(profile: AugmentationProfile, input_size: tuple[int, int]) -> list[dict[str, Any]]:
    """Build recipe-faithful CPU augmentation lists by profile name."""
    size_list = list(input_size)
    if profile == "minimal":
        # Mask R-CNN / Mask2Former / EoMT baseline.
        return [
            {
                "class_path": "getitune.data.augmentation.transforms.Resize",
                "init_args": {"size": size_list, "keep_aspect_ratio": True},
            },
            {
                "class_path": "torchvision.transforms.v2.RandomHorizontalFlip",
                "init_args": {"p": 0.5},
            },
        ]
    if profile == "crop_zoom":
        # RF-DETR instance segmentation recipe.
        return [
            {
                "class_path": "torchvision.transforms.v2.RandomZoomOut",
                "init_args": {"fill": 0, "p": 0.5},
            },
            {
                "class_path": "getitune.data.augmentation.transforms.RandomIoUCrop",
                "init_args": {},
            },
            {
                "class_path": "torchvision.transforms.v2.SanitizeBoundingBoxes",
                "init_args": {"min_size": 1},
            },
            {
                "class_path": "getitune.data.augmentation.transforms.Resize",
                "init_args": {"size": size_list, "keep_aspect_ratio": False},
            },
        ]
    if profile == "mosaic":
        # YOLO11 / YOLO26 / RTMDet instance segmentation recipe.
        return [
            {
                "class_path": "getitune.data.augmentation.transforms.CachedMosaic",
                "init_args": {
                    "img_scale": size_list,
                    "max_cached_images": 20,
                    "random_pop": False,
                    "pad_val": 114.0,
                    "p": 1.0,
                    "scale": 0.5,
                    "translate": 0.1,
                    "area_thr": 0.01,
                },
            },
            {
                "class_path": "getitune.data.augmentation.transforms.FilterBoundingBoxes",
                "init_args": {"min_wh": 2, "max_aspect_ratio": 20.0, "min_area": 4.0},
            },
            {
                "class_path": "torchvision.transforms.v2.RandomHorizontalFlip",
                "init_args": {"p": 0.5},
            },
        ]
    msg = f"Unknown augmentation profile: {profile!r}"
    raise ValueError(msg)


def _subset_config(
    input_size: tuple[int, int],
    batch_size: int,
    num_workers: int,
    annotation_format: Literal["auto", "polygon", "mask"] = "auto",
    profile: AugmentationProfile = "minimal",
) -> SubsetConfig:
    """Build an identical CPU pipeline across benchmark arms."""
    return SubsetConfig(
        batch_size=batch_size,
        subset_name="train",
        num_workers=num_workers,
        input_size=input_size,
        annotation_format=annotation_format,
        augmentations_cpu=_cpu_augmentations(profile, input_size),
        augmentations_gpu=[],
    )


def run_once(
    data_root: Path,
    task: TaskType,
    *,
    annotation_format: Literal["auto", "polygon", "mask"] = "auto",
    profile: AugmentationProfile = "minimal",
    input_size: tuple[int, int] = (1024, 1024),
    batch_size: int = 8,
    num_workers: int = 2,
    max_batches: int | None = 50,
    warmup_batches: int = 2,
    tile_config: TileConfig | None = None,
) -> RunResult:
    """Measure end-to-end DataLoader throughput and peak worker RSS.

    Uses a fixed-seed deterministic shuffle capped at one epoch (``min(max_batches, len(loader))``)
    so paired arms see identical batches without wrapping around on small datasets.
    """
    dataset_arg = import_dataset(data_root)
    dm_subset = dataset_arg.filter_by_subset(Subset.TRAINING)
    cfg = _subset_config(
        input_size,
        batch_size,
        num_workers,
        annotation_format=annotation_format,
        profile=profile,
    )
    vision_dataset = DatasetFactory.create(task=task, dm_subset=dm_subset, cfg_subset=cfg)
    if tile_config is not None:
        vision_dataset = TileDatasetFactory.create(dataset=vision_dataset, tile_config=tile_config)

    if num_workers > 0 and hasattr(vision_dataset.transforms, "prepare"):
        vision_dataset.transforms.prepare(vision_dataset)

    loader = DataLoader(
        vision_dataset,
        batch_size=batch_size,
        shuffle=True,
        generator=torch.Generator().manual_seed(0),
        num_workers=num_workers,
        collate_fn=vision_dataset.collate_fn,
        pin_memory=torch.cuda.is_available(),
        persistent_workers=bool(num_workers),
        drop_last=True,
    )

    total_batches = len(loader)
    target_batches = total_batches if max_batches is None else min(max_batches, total_batches)
    sampler = PeakRSSSampler(interval_s=0.02)
    seen = 0
    with sampler.sampling():
        # Warm up persistent workers on a separate pass so small datasets do not lose batches.
        warmup_iter = iter(loader)
        for _ in range(min(warmup_batches, total_batches)):
            if next(warmup_iter, None) is None:
                break

        iterator = iter(loader)
        start = time.perf_counter()
        for _ in range(target_batches):
            if next(iterator, None) is None:
                break
            seen += 1
        wall_s = time.perf_counter() - start

    num_samples = seen * batch_size
    resolved_format = getattr(vision_dataset, "annotation_format", annotation_format)
    return RunResult(
        task=task.name,
        annotation_format=str(resolved_format),
        profile=profile,
        num_workers=num_workers,
        batch_size=batch_size,
        measured_batches=seen,
        total_batches=total_batches,
        num_samples=num_samples,
        wall_s=round(wall_s, 4),
        samples_per_s=round(num_samples / wall_s, 3) if wall_s else 0.0,
        peak_worker_rss_mb=round(sampler.peak_worker_mb, 1),
    )


def _synthetic_sample_annotations(
    *,
    image_size: int,
    instances: int,
    vertices: int,
    seed: int = 0,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Generate deterministic synthetic polygons and matching xyxy bboxes for one image."""
    rng = torch.Generator().manual_seed(seed)
    radius = image_size / (2.0 * max(1, int(instances**0.5)) + 2.0)
    angles = torch.linspace(0.0, 2.0 * torch.pi, vertices + 1)[:-1]
    rings: list[torch.Tensor] = []
    boxes: list[list[float]] = []
    for _ in range(instances):
        cx = float(torch.empty(1).uniform_(radius, image_size - radius, generator=rng).item())
        cy = float(torch.empty(1).uniform_(radius, image_size - radius, generator=rng).item())
        radii = radius * torch.empty(vertices).uniform_(0.6, 1.0, generator=rng)
        pts = torch.stack([cx + radii * torch.cos(angles), cy + radii * torch.sin(angles)], dim=1)
        rings.append(pts)
        boxes.append([float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max())])

    polygons = pad_polygons(rings, canvas_size=(image_size, image_size))
    bboxes = torch.tensor(boxes, dtype=torch.float32)
    return polygons, bboxes


def _median_ms(fn: Callable[[], object], *, warmup: int, iters: int, device: str) -> float:
    """Measure median execution latency in milliseconds."""
    for _ in range(warmup):
        fn()
    samples_ms: list[float] = []
    for _ in range(iters):
        sync_device(device)
        t0 = time.perf_counter()
        fn()
        sync_device(device)
        samples_ms.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(samples_ms), 4)


def benchmark_model_boundary(
    *,
    image_size: int,
    instances: int,
    vertices: int,
    roi_output_size: tuple[int, int] = (28, 28),
    iters: int = 15,
    warmup: int = 3,
    device: str | None = None,
) -> dict[str, Any]:
    """Compare median per-image latency and dense memory across polygon consumers.

    1. ``full_canvas_rasterize`` — dense ``(N, H, W)`` masks (RTMDet / RFDETR / EdgeCrafter training).
    2. ``roi_rasterize_crop`` — RoI-only ``(N, 28, 28)`` targets (Mask R-CNN / TVMaskRCNN training).
    3. ``direct_rle_from_polygons`` — COCO RLE without dense masks (eval / Ultralytics / OV / HF metrics).
    """
    if device is None:
        device = _default_accel_device()

    polygons, proposals = _synthetic_sample_annotations(
        image_size=image_size,
        instances=instances,
        vertices=vertices,
        seed=0,
    )
    polygons_dev = polygons.to(device)
    proposals_dev = proposals.to(device)
    gt_inds = torch.arange(instances, dtype=torch.long, device=device)

    _reset_peak_vram(device)
    full_ms = _median_ms(
        lambda: rasterize(polygons_dev, canvas_size=(image_size, image_size), dtype=torch.uint8),
        warmup=warmup,
        iters=iters,
        device=device,
    )
    full_vram_mb = _peak_vram_mb(device)

    _reset_peak_vram(device)
    roi_ms = _median_ms(
        lambda: rasterize_crop(polygons_dev, proposals_dev, roi_output_size, gt_inds, dtype=torch.float32),
        warmup=warmup,
        iters=iters,
        device=device,
    )
    roi_vram_mb = _peak_vram_mb(device)

    rle_ms = _median_ms(
        lambda: RLEMasks.from_polygons(polygons, (image_size, image_size)),
        warmup=warmup,
        iters=iters,
        device="cpu",
    )

    full_mb = round((instances * image_size * image_size) / 2**20, 3)
    roi_mb = round((instances * roi_output_size[0] * roi_output_size[1] * 4) / 2**20, 3)
    report = {
        "image_size": image_size,
        "instances": instances,
        "vertices": vertices,
        "device": device,
        "full_canvas_rasterize_ms": full_ms,
        "roi_rasterize_crop_ms": roi_ms,
        "direct_rle_from_polygons_ms": rle_ms,
        "full_canvas_dense_mb": full_mb,
        "roi_target_mb": roi_mb,
        "full_canvas_peak_vram_mb": full_vram_mb,
        "roi_crop_peak_vram_mb": roi_vram_mb,
        "roi_speedup_over_full": round(full_ms / roi_ms, 2) if roi_ms else float("inf"),
        "rle_speedup_over_full": round(full_ms / rle_ms, 2) if rle_ms else float("inf"),
    }
    vram_note = (
        f" | vram full={full_vram_mb:.1f}MB roi={roi_vram_mb:.1f}MB"
        if full_vram_mb is not None and roi_vram_mb is not None
        else ""
    )
    logger.info(
        "[model_boundary %dx%d n=%d v=%d (%s)] full=%.3fms (%.2fMB) | roi=%.3fms (%.3fMB, %.2fx) | rle=%.3fms (%.2fx)%s",
        image_size,
        image_size,
        instances,
        vertices,
        device,
        full_ms,
        full_mb,
        roi_ms,
        roi_mb,
        report["roi_speedup_over_full"],
        rle_ms,
        report["rle_speedup_over_full"],
        vram_note,
    )
    return report


def benchmark_gpu_augmentation(
    *,
    image_size: int,
    instances: int,
    vertices: int,
    batch_size: int = 2,
    iters: int = 10,
    warmup: int = 2,
    device: str | None = None,
) -> dict[str, Any]:
    """Compare Kornia ``GPUAugmentationPipeline`` batch latency and peak VRAM for masks vs polygons."""
    if device is None:
        device = _default_accel_device()

    pipeline = _build_gpu_aug_pipeline(device)

    images_cpu = torch.rand((batch_size, 3, image_size, image_size), dtype=torch.float32)
    polygons_cpu: list[torch.Tensor] = []
    masks_cpu: list[torch.Tensor] = []
    bboxes_cpu: list[torch.Tensor] = []
    labels_cpu: list[torch.Tensor] = []
    for i in range(batch_size):
        poly, boxes = _synthetic_sample_annotations(
            image_size=image_size,
            instances=instances,
            vertices=vertices,
            seed=i,
        )
        polygons_cpu.append(poly)
        masks_cpu.append(rasterize(poly, canvas_size=(image_size, image_size), dtype=torch.uint8))
        bboxes_cpu.append(boxes)
        labels_cpu.append(torch.zeros(instances, dtype=torch.long))

    def _run_arm(*, use_masks: bool) -> tuple[float, float | None, float | None]:
        images_dev = images_cpu.to(device)
        labels_dev = [x.to(device) for x in labels_cpu]
        bboxes_dev = [x.to(device) for x in bboxes_cpu]
        masks_dev = [x.to(device) for x in masks_cpu] if use_masks else None
        polygons_dev = [x.to(device) for x in polygons_cpu] if not use_masks else None

        _reset_peak_vram(device)
        aug_ms = _median_ms(
            lambda: pipeline(
                images=images_dev,
                labels=labels_dev,
                bboxes=bboxes_dev,
                masks=masks_dev,
                polygons=polygons_dev,
            ),
            warmup=warmup,
            iters=iters,
            device=device,
        )
        peak_vram = _peak_vram_mb(device)

        h2d_plus_aug_ms: float | None = None
        if device != "cpu":
            h2d_plus_aug_ms = _median_ms(
                lambda: pipeline(
                    images=images_cpu.to(device),
                    labels=[x.to(device) for x in labels_cpu],
                    bboxes=[x.to(device) for x in bboxes_cpu],
                    masks=[x.to(device) for x in masks_cpu] if use_masks else None,
                    polygons=[x.to(device) for x in polygons_cpu] if not use_masks else None,
                ),
                warmup=warmup,
                iters=iters,
                device=device,
            )
        return aug_ms, h2d_plus_aug_ms, peak_vram

    mask_ms, mask_h2d_ms, mask_vram_mb = _run_arm(use_masks=True)
    polygon_ms, polygon_h2d_ms, polygon_vram_mb = _run_arm(use_masks=False)

    mask_mb = round(sum(m.numel() * m.element_size() for m in masks_cpu) / 2**20, 3)
    polygon_mb = round(sum(p.numel() * p.element_size() for p in polygons_cpu) / 2**20, 4)
    speedup = round(mask_ms / polygon_ms, 2) if polygon_ms else float("inf")
    h2d_speedup = round(mask_h2d_ms / polygon_h2d_ms, 2) if (mask_h2d_ms and polygon_h2d_ms) else None
    report = {
        "image_size": image_size,
        "instances": instances,
        "vertices": vertices,
        "batch_size": batch_size,
        "device": device,
        "mask_batch_ms": mask_ms,
        "polygon_batch_ms": polygon_ms,
        "polygon_speedup_over_mask": speedup,
        "mask_h2d_plus_aug_ms": mask_h2d_ms,
        "polygon_h2d_plus_aug_ms": polygon_h2d_ms,
        "h2d_plus_aug_speedup": h2d_speedup,
        "mask_peak_vram_mb": mask_vram_mb,
        "polygon_peak_vram_mb": polygon_vram_mb,
        "mask_batch_mb": mask_mb,
        "polygon_batch_mb": polygon_mb,
    }
    vram_note = (
        f" | vram mask={mask_vram_mb:.1f}MB poly={polygon_vram_mb:.1f}MB"
        if mask_vram_mb is not None and polygon_vram_mb is not None
        else ""
    )
    h2d_note = f" | h2d+aug={mask_h2d_ms:.2f}ms->{polygon_h2d_ms:.2f}ms ({h2d_speedup:.2f}x)" if h2d_speedup else ""
    logger.info(
        "[gpu_aug %dx%d n=%d v=%d bs=%d (%s)] mask=%.2fms (%.2fMB) | poly=%.2fms (%.4fMB) | speedup=%.2fx%s%s",
        image_size,
        image_size,
        instances,
        vertices,
        batch_size,
        device,
        mask_ms,
        mask_mb,
        polygon_ms,
        polygon_mb,
        speedup,
        h2d_note,
        vram_note,
    )
    return report


def benchmark_gpu_augmentation_dataset(
    data_root: Path,
    *,
    input_size: tuple[int, int] = (1024, 1024),
    batch_size: int = 4,
    max_batches: int | None = 50,
    warmup_batches: int = 2,
    device: str | None = None,
) -> dict[str, Any]:
    """Measure Kornia ``GPUAugmentationPipeline`` (H2D + aug latency and peak VRAM) on real dataset batches.

    Uses a fixed-seed shuffle so both ``mask`` and ``polygon`` arms process the exact same
    representative sequence of batches without wrapping around on small datasets.
    Pass ``max_batches=None`` to measure a full epoch.
    """
    if device is None:
        device = _default_accel_device()

    dm_subset = import_dataset(data_root).filter_by_subset(Subset.TRAINING)
    pipeline = _build_gpu_aug_pipeline(device)
    use_pinned = device.startswith("cuda")

    def _run_batch(batch: SampleBatch) -> float:
        images = batch.images
        if not isinstance(images, torch.Tensor):
            msg = "Expected stacked tensor images from DataLoader"
            raise TypeError(msg)
        sync_device(device)
        t0 = time.perf_counter()
        pipeline(
            images=images.to(device, non_blocking=use_pinned),
            labels=[x.to(device, non_blocking=use_pinned) for x in batch.labels] if batch.labels else None,
            bboxes=[x.to(device, non_blocking=use_pinned) for x in batch.bboxes] if batch.bboxes else None,
            masks=[x.to(device, non_blocking=use_pinned) for x in batch.masks] if batch.masks else None,
            polygons=[x.to(device, non_blocking=use_pinned) for x in batch.polygons] if batch.polygons else None,
        )
        sync_device(device)
        return (time.perf_counter() - t0) * 1000.0

    def _run_arm(fmt: Literal["mask", "polygon"]) -> tuple[float, float, float | None, int, int]:
        cfg = SubsetConfig(
            batch_size=batch_size,
            subset_name="train",
            num_workers=0,
            input_size=input_size,
            annotation_format=fmt,
            augmentations_cpu=[
                {
                    "class_path": "getitune.data.augmentation.transforms.Resize",
                    "init_args": {"size": list(input_size), "keep_aspect_ratio": True},
                },
            ],
            augmentations_gpu=[],
        )
        ds = DatasetFactory.create(task=TaskType.INSTANCE_SEGMENTATION, dm_subset=dm_subset, cfg_subset=cfg)
        warmup_loader = DataLoader(
            ds,
            batch_size=batch_size,
            collate_fn=ds.collate_fn,
            pin_memory=use_pinned,
            drop_last=True,
        )
        for idx, batch in enumerate(warmup_loader):
            if idx >= warmup_batches:
                break
            _run_batch(batch)

        loader = DataLoader(
            ds,
            batch_size=batch_size,
            shuffle=True,
            generator=torch.Generator().manual_seed(0),
            collate_fn=ds.collate_fn,
            pin_memory=use_pinned,
            drop_last=True,
        )
        total_batches = len(loader)
        limit = total_batches if max_batches is None else min(max_batches, total_batches)

        _reset_peak_vram(device)
        timings_ms: list[float] = []
        ann_bytes_samples: list[int] = []
        for idx, batch in enumerate(loader):
            if idx >= limit:
                break
            timings_ms.append(_run_batch(batch))
            carriers = batch.masks if fmt == "mask" else batch.polygons
            ann_bytes_samples.append(
                sum(t.numel() * t.element_size() for t in carriers) if carriers is not None else 0,
            )

        median_ms = round(statistics.median(timings_ms), 4) if timings_ms else 0.0
        mean_mb = round((statistics.mean(ann_bytes_samples) / 2**20), 4) if ann_bytes_samples else 0.0
        return median_ms, mean_mb, _peak_vram_mb(device), len(timings_ms), total_batches

    mask_ms, mask_mb, mask_vram_mb, measured, total_batches = _run_arm("mask")
    poly_ms, poly_mb, poly_vram_mb, _, _ = _run_arm("polygon")
    speedup = round(mask_ms / poly_ms, 2) if poly_ms else float("inf")
    report = {
        "dataset": str(data_root),
        "input_size": list(input_size),
        "batch_size": batch_size,
        "measured_batches": measured,
        "total_batches": total_batches,
        "device": device,
        "mask_h2d_plus_aug_ms": mask_ms,
        "polygon_h2d_plus_aug_ms": poly_ms,
        "polygon_speedup_over_mask": speedup,
        "mask_mean_batch_mb": mask_mb,
        "polygon_mean_batch_mb": poly_mb,
        "mask_peak_vram_mb": mask_vram_mb,
        "polygon_peak_vram_mb": poly_vram_mb,
    }
    vram_note = (
        f" | vram mask={mask_vram_mb:.1f}MB poly={poly_vram_mb:.1f}MB"
        if mask_vram_mb is not None and poly_vram_mb is not None
        else ""
    )
    logger.info(
        "[gpu_aug_dataset %s bs=%d batches=%d/%d (%s)] mask=%.2fms (%.3fMB) | poly=%.2fms (%.4fMB) | speedup=%.2fx%s",
        data_root.name,
        batch_size,
        measured,
        total_batches,
        device,
        mask_ms,
        mask_mb,
        poly_ms,
        poly_mb,
        speedup,
        vram_note,
    )
    return report


def benchmark_ultralytics_collate(
    *,
    image_size: int,
    instances: int,
    vertices: int,
    batch_size: int = 4,
    mask_ratio: int = 4,
    iters: int = 15,
    warmup: int = 3,
) -> dict[str, Any]:
    """Compare Ultralytics ``instance_seg_collate_fn`` on dense masks vs normalized polygon segments.

    On the polygon path, ``instance_seg_collate_fn`` sorts by shoelace area and rasterizes once at
    proto resolution (``image_size // mask_ratio``) instead of collating full-resolution dense masks.
    """
    mask_batch: list[dict[str, Any]] = []
    poly_batch: list[dict[str, Any]] = []
    for i in range(batch_size):
        poly, boxes_xyxy = _synthetic_sample_annotations(
            image_size=image_size,
            instances=instances,
            vertices=vertices,
            seed=i,
        )
        dense_masks = rasterize(poly, canvas_size=(image_size, image_size), dtype=torch.uint8)
        segments = poly.clone().float() / float(image_size)
        x1, y1, x2, y2 = boxes_xyxy.unbind(dim=-1)
        boxes_xywh = torch.stack(
            [
                (x1 + x2) * 0.5 / image_size,
                (y1 + y2) * 0.5 / image_size,
                (x2 - x1) / image_size,
                (y2 - y1) / image_size,
            ],
            dim=-1,
        )
        common = {
            "img": torch.rand((3, image_size, image_size), dtype=torch.float32),
            "cls": torch.zeros((instances, 1), dtype=torch.float32),
            "bboxes": boxes_xywh,
            "ori_shape": (image_size, image_size),
            "resized_shape": (image_size, image_size),
            "ratio_pad": ((1.0, 1.0), (0.0, 0.0)),
        }
        mask_batch.append({**common, "masks": dense_masks})
        poly_batch.append({**common, "segments": segments})

    mask_ms = _median_ms(
        lambda: instance_seg_collate_fn(mask_batch, mask_ratio=mask_ratio),
        warmup=warmup,
        iters=iters,
        device="cpu",
    )
    poly_ms = _median_ms(
        lambda: instance_seg_collate_fn(poly_batch, mask_ratio=mask_ratio),
        warmup=warmup,
        iters=iters,
        device="cpu",
    )
    mask_out = instance_seg_collate_fn(mask_batch, mask_ratio=mask_ratio)
    poly_out = instance_seg_collate_fn(poly_batch, mask_ratio=mask_ratio)

    mask_in_mb = round(sum(b["masks"].numel() * b["masks"].element_size() for b in mask_batch) / 2**20, 3)
    poly_in_mb = round(sum(b["segments"].numel() * b["segments"].element_size() for b in poly_batch) / 2**20, 4)
    mask_out_mb = round(
        (mask_out["masks"].numel() * mask_out["masks"].element_size() + mask_out["sem_masks"].numel() * 4) / 2**20,
        3,
    )
    poly_out_mb = round(
        (poly_out["masks"].numel() * poly_out["masks"].element_size() + poly_out["sem_masks"].numel() * 4) / 2**20,
        3,
    )
    speedup = round(mask_ms / poly_ms, 2) if poly_ms else float("inf")
    report = {
        "image_size": image_size,
        "instances": instances,
        "vertices": vertices,
        "batch_size": batch_size,
        "mask_ratio": mask_ratio,
        "mask_collate_ms": mask_ms,
        "polygon_collate_ms": poly_ms,
        "polygon_speedup_over_mask": speedup,
        "mask_input_mb": mask_in_mb,
        "polygon_input_mb": poly_in_mb,
        "mask_output_mb": mask_out_mb,
        "polygon_output_mb": poly_out_mb,
    }
    logger.info(
        "[ultralytics_collate %dx%d n=%d v=%d bs=%d r=%d] mask=%.2fms (in=%.2fMB out=%.2fMB) | "
        "poly=%.2fms (in=%.4fMB out=%.2fMB) | speedup=%.2fx",
        image_size,
        image_size,
        instances,
        vertices,
        batch_size,
        mask_ratio,
        mask_ms,
        mask_in_mb,
        mask_out_mb,
        poly_ms,
        poly_in_mb,
        poly_out_mb,
        speedup,
    )
    return report


def control_experiment(
    data_root: Path,
    *,
    profile: AugmentationProfile = "minimal",
    input_size: tuple[int, int] = (1024, 1024),
    batch_size: int = 8,
    num_workers: int = 8,
    max_batches: int | None = 50,
) -> dict[str, Any]:
    """Run the 3-arm control: detection vs dense-mask vs polygon instance segmentation."""
    det = run_once(
        data_root,
        TaskType.DETECTION,
        profile=profile,
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
    )
    seg_poly = run_once(
        data_root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        profile=profile,
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
    )
    seg_mask = run_once(
        data_root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
        profile=profile,
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
    )
    mask_ratio = det.samples_per_s / seg_mask.samples_per_s if seg_mask.samples_per_s else float("inf")
    poly_ratio = det.samples_per_s / seg_poly.samples_per_s if seg_poly.samples_per_s else float("inf")
    poly_speedup = seg_poly.samples_per_s / seg_mask.samples_per_s if seg_mask.samples_per_s else float("inf")
    rss_reduction = (
        round(seg_mask.peak_worker_rss_mb / seg_poly.peak_worker_rss_mb, 2) if seg_poly.peak_worker_rss_mb else None
    )
    payload = {
        "detection": asdict(det),
        "instance_segmentation_mask": asdict(seg_mask),
        "instance_segmentation_polygon": asdict(seg_poly),
        "mask_vs_detection_ratio": round(mask_ratio, 3),
        "polygon_vs_detection_ratio": round(poly_ratio, 3),
        "polygon_speedup_over_mask": round(poly_speedup, 3),
        "worker_rss_reduction_x": rss_reduction,
    }
    logger.info(
        "[control %s batches=%d/%d] det=%.1f | mask=%.1f (%.1fMB) | poly=%.1f (%.1fMB) samp/s | "
        "poly/mask=%.2fx | rss_reduction=%sx",
        data_root.name,
        seg_poly.measured_batches,
        seg_poly.total_batches,
        det.samples_per_s,
        seg_mask.samples_per_s,
        seg_mask.peak_worker_rss_mb,
        seg_poly.samples_per_s,
        seg_poly.peak_worker_rss_mb,
        payload["polygon_speedup_over_mask"],
        rss_reduction,
    )
    return payload


def write_report(payload: dict[str, Any], out_path: Path) -> Path:
    """Persist a benchmark payload as JSON."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2))
    return out_path
