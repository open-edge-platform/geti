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
from tests.benchmarks.rss import PeakRSSSampler
from torch.utils.data import DataLoader

from getitune.config.data import SubsetConfig
from getitune.data.entity.polygons import pad_polygons
from getitune.data.entity.rasterization import rasterize, rasterize_crop
from getitune.data.factory import DatasetFactory
from getitune.data.utils.structures.mask.mask_util import RLEMasks
from getitune.types import TaskType
from getitune.utils.device import is_xpu_available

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


@dataclass
class RunResult:
    """Outcome of one preprocessing DataLoader run."""

    task: str
    annotation_format: str
    num_workers: int
    batch_size: int
    num_samples: int
    wall_s: float
    samples_per_s: float
    peak_worker_rss_mb: float


def _subset_config(
    input_size: tuple[int, int],
    batch_size: int,
    num_workers: int,
    annotation_format: Literal["auto", "polygon", "mask"] = "auto",
) -> SubsetConfig:
    """Build an identical CPU pipeline across benchmark arms."""
    return SubsetConfig(
        batch_size=batch_size,
        subset_name="train",
        num_workers=num_workers,
        input_size=input_size,
        annotation_format=annotation_format,
        augmentations_cpu=[
            {
                "class_path": "getitune.data.augmentation.transforms.Resize",
                "init_args": {"size": list(input_size), "keep_aspect_ratio": True},
            },
            {
                "class_path": "torchvision.transforms.v2.RandomHorizontalFlip",
                "init_args": {"p": 0.5},
            },
        ],
        augmentations_gpu=[],
    )


def run_once(
    data_root: Path,
    task: TaskType,
    *,
    annotation_format: Literal["auto", "polygon", "mask"] = "auto",
    input_size: tuple[int, int] = (1024, 1024),
    batch_size: int = 8,
    num_workers: int = 2,
    max_batches: int = 60,
    warmup_batches: int = 2,
) -> RunResult:
    """Measure end-to-end DataLoader throughput and peak worker RSS."""
    dataset_arg = import_dataset(data_root)
    dm_subset = dataset_arg.filter_by_subset(Subset.TRAINING)
    cfg = _subset_config(input_size, batch_size, num_workers, annotation_format=annotation_format)
    vision_dataset = DatasetFactory.create(task=task, dm_subset=dm_subset, cfg_subset=cfg)

    loader = DataLoader(
        vision_dataset,
        batch_size=batch_size,
        num_workers=num_workers,
        collate_fn=vision_dataset.collate_fn,
        pin_memory=torch.cuda.is_available(),
        persistent_workers=bool(num_workers),
        drop_last=True,
    )

    sampler = PeakRSSSampler(interval_s=0.02)
    seen = 0
    with sampler.sampling():
        iterator = iter(loader)
        for _ in range(min(warmup_batches, max_batches)):
            next(iterator, None)

        start = time.perf_counter()
        for _ in range(max_batches):
            batch = next(iterator, None)
            if batch is None:
                iterator = iter(loader)
                batch = next(iterator, None)
                if batch is None:
                    break
            seen += 1
        wall_s = time.perf_counter() - start

    num_samples = seen * batch_size
    resolved_format = getattr(vision_dataset, "annotation_format", annotation_format)
    return RunResult(
        task=task.name,
        annotation_format=str(resolved_format),
        num_workers=num_workers,
        batch_size=batch_size,
        num_samples=num_samples,
        wall_s=round(wall_s, 4),
        samples_per_s=round(num_samples / wall_s, 3) if wall_s else 0.0,
        peak_worker_rss_mb=round(sampler.peak_worker_mb, 1),
    )


def benchmark_model_boundary(
    *,
    image_size: int,
    instances: int,
    vertices: int,
    roi_output_size: tuple[int, int] = (28, 28),
    iters: int = 15,
    warmup: int = 3,
    device: str = "cpu",
) -> dict[str, Any]:
    """Compare median per-image latency and dense memory across polygon consumers.

    1. ``full_canvas_rasterize`` — dense ``(N, H, W)`` masks (RTMDet / RFDETR / EdgeCrafter training).
    2. ``roi_rasterize_crop`` — RoI-only ``(N, 28, 28)`` targets (Mask R-CNN / TVMaskRCNN training).
    3. ``direct_rle_from_polygons`` — COCO RLE without dense masks (eval / Ultralytics / OV / HF metrics).
    """
    rng = torch.Generator().manual_seed(0)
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
    polygons_dev = polygons.to(device)
    proposals = torch.tensor(boxes, dtype=torch.float32, device=device)
    gt_inds = torch.arange(instances, dtype=torch.long, device=device)

    def _median_ms(fn: Callable[[], object]) -> float:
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

    full_ms = _median_ms(lambda: rasterize(polygons_dev, canvas_size=(image_size, image_size), dtype=torch.uint8))
    roi_ms = _median_ms(lambda: rasterize_crop(polygons_dev, proposals, roi_output_size, gt_inds, dtype=torch.float32))
    rle_ms = _median_ms(lambda: RLEMasks.from_polygons(polygons, (image_size, image_size)))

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
        "roi_speedup_over_full": round(full_ms / roi_ms, 2) if roi_ms else float("inf"),
        "rle_speedup_over_full": round(full_ms / rle_ms, 2) if rle_ms else float("inf"),
    }
    logger.info(
        "[model_boundary %dx%d n=%d v=%d] full=%.3fms (%.2fMB) | roi=%.3fms (%.3fMB, %.2fx) | rle=%.3fms (%.2fx)",
        image_size,
        image_size,
        instances,
        vertices,
        full_ms,
        full_mb,
        roi_ms,
        roi_mb,
        report["roi_speedup_over_full"],
        rle_ms,
        report["rle_speedup_over_full"],
    )
    return report


def control_experiment(
    data_root: Path,
    *,
    input_size: tuple[int, int] = (1024, 1024),
    batch_size: int = 8,
    num_workers: int = 8,
    max_batches: int = 60,
) -> dict[str, Any]:
    """Run the 3-arm control: detection vs dense-mask vs polygon instance segmentation."""
    det = run_once(
        data_root,
        TaskType.DETECTION,
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
    )
    seg_poly = run_once(
        data_root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
    )
    seg_mask = run_once(
        data_root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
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
        "[control] det=%.1f | mask=%.1f (%.1fMB) | poly=%.1f (%.1fMB) samp/s | poly/mask=%.2fx | rss_reduction=%sx",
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
