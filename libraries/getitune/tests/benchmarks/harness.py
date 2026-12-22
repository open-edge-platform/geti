# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Preprocessing throughput harness: detection control vs instance segmentation."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import torch
from getidata.export_import import import_dataset
from getidata.fields import Subset
from tests.benchmarks.instrument import (
    instrument_cpu_transforms,
    instrument_pipeline,
    time_schema_conversion,
)
from tests.benchmarks.rss import PeakRSSSampler
from tests.benchmarks.timing import StageTimer, sync_device
from torch.utils.data import DataLoader

from getitune.config.data import SubsetConfig
from getitune.data.entity.polygons import pad_polygons
from getitune.data.entity.rasterization import rasterize, rasterize_crop
from getitune.data.factory import DatasetFactory
from getitune.data.utils.structures.mask.mask_util import RLEMasks
from getitune.types import TaskType


@dataclass
class RunResult:
    """Outcome of one preprocessing harness run."""

    task: str
    annotation_format: str
    num_workers: int
    batch_size: int
    num_batches: int
    num_samples: int
    wall_s: float
    samples_per_s: float
    peak_total_rss_mb: float
    peak_worker_rss_mb: float
    schema_ms: float = 0.0
    accounted_ms: float = 0.0
    attribution: list[dict[str, Any]] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        """Fraction of wall time explained by the top-level attribution stages."""
        return self.accounted_ms / (self.wall_s * 1000.0) if self.wall_s else 0.0


def _subset_config(
    input_size: tuple[int, int],
    batch_size: int,
    num_workers: int,
    annotation_format: Literal["auto", "polygon", "mask"] = "auto",
) -> SubsetConfig:
    """Build an identical CPU pipeline across benchmark arms.

    Every arm must see the same augmentation list so any delta reflects
    annotation-carrier cost rather than recipe differences.
    """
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
    num_workers: int = 0,
    max_batches: int = 60,
    warmup_batches: int = 2,
    attribute: bool = True,
) -> RunResult:
    """Measure one ``(dataset, task, annotation_format)`` combination.

    Args:
        data_root: Dataset root readable by ``import_dataset``.
        task: ``DETECTION`` for the control arm, ``INSTANCE_SEGMENTATION`` for
            the mask or polygon treatment arm.
        annotation_format: ``"polygon"``, ``"mask"``, or ``"auto"``.
        input_size: Target resize, identical across arms.
        batch_size: Dataloader batch size, identical across arms.
        num_workers: Use 0 for per-stage attribution, >0 for worker throughput.
        max_batches: Measured batches to consume after warmup.
        warmup_batches: Initial batches discarded before timing begins.
        attribute: Install per-stage timing hooks (only active at
            ``num_workers=0``).

    Returns:
        Throughput, peak RSS, and (when ``attribute``) per-stage attribution.
    """
    timer = StageTimer(warmup_iters=0)
    dataset_arg = import_dataset(data_root)
    dm_subset = dataset_arg.filter_by_subset(Subset.TRAINING)
    cfg = _subset_config(input_size, batch_size, num_workers, annotation_format=annotation_format)

    with time_schema_conversion(timer):
        vision_dataset = DatasetFactory.create(task=task, dm_subset=dm_subset, cfg_subset=cfg)
    schema_ms = timer.pop_stage_ms("convert_to_schema")

    sampler = PeakRSSSampler()

    # Worker processes are spawned on macOS/Windows, which pickles ``collate_fn``
    # by qualified name; a patched module global fails that identity check.
    # The hooks would also record into worker-local timer copies, so they are
    # only installed for the serial, attributing configuration.
    instrument = attribute and num_workers == 0

    seen = 0
    with ExitStack() as stack:
        stack.enter_context(sampler.sampling())
        if instrument:
            stack.enter_context(instrument_pipeline(timer))
            stack.enter_context(instrument_cpu_transforms(vision_dataset.transforms, timer))

        # Construct DataLoader inside the instrumentation context so
        # ``vision_dataset.collate_fn`` captures the patched ``_default_collate_fn``.
        loader = DataLoader(
            vision_dataset,
            batch_size=batch_size,
            num_workers=num_workers,
            collate_fn=vision_dataset.collate_fn,
            pin_memory=torch.cuda.is_available(),
            persistent_workers=bool(num_workers),
            drop_last=True,
        )

        # Warmup: spin up workers, lazy-load tables, warm allocators.
        iterator = iter(loader)
        for _ in range(min(warmup_batches, max_batches)):
            next(iterator, None)

        # Reset timer right after warmup so ``accounted_ms`` and ``wall_s``
        # cover the exact same measured batches.
        timer.reset()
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
        num_batches=seen,
        num_samples=num_samples,
        wall_s=round(wall_s, 4),
        samples_per_s=round(num_samples / wall_s, 3) if wall_s else 0.0,
        peak_total_rss_mb=round(sampler.peak_total_mb, 1),
        peak_worker_rss_mb=round(sampler.peak_worker_mb, 1),
        schema_ms=round(schema_ms, 3),
        accounted_ms=round(timer.accounted_ms, 3),
        attribution=timer.attribution() if instrument else [],
    )


def benchmark_model_boundary(
    *,
    image_size: int,
    instances: int,
    vertices: int,
    roi_output_size: tuple[int, int] = (28, 28),
    iters: int = 10,
    warmup: int = 2,
    device: str = "cpu",
) -> dict[str, Any]:
    """Compare post-augmentation polygon consumption costs at the model boundary.

    Measures three target paths on identical synthetic polygons:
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

    def _measure(fn: Callable[[], object]) -> float:
        for _ in range(warmup):
            fn()
        sync_device(device)
        t0 = time.perf_counter()
        for _ in range(iters):
            fn()
        sync_device(device)
        return round((time.perf_counter() - t0) * 1000.0 / iters, 4)

    full_ms = _measure(lambda: rasterize(polygons_dev, canvas_size=(image_size, image_size), dtype=torch.uint8))
    roi_ms = _measure(lambda: rasterize_crop(polygons_dev, proposals, roi_output_size, gt_inds, dtype=torch.float32))
    rle_ms = _measure(lambda: RLEMasks.from_polygons(polygons, (image_size, image_size)))

    full_bytes = instances * image_size * image_size
    roi_bytes = instances * roi_output_size[0] * roi_output_size[1] * 4
    return {
        "image_size": image_size,
        "instances": instances,
        "vertices": vertices,
        "device": device,
        "full_canvas_rasterize_ms": full_ms,
        "roi_rasterize_crop_ms": roi_ms,
        "direct_rle_from_polygons_ms": rle_ms,
        "full_canvas_dense_mb": round(full_bytes / 2**20, 3),
        "roi_target_mb": round(roi_bytes / 2**20, 3),
        "roi_speedup_over_full": round(full_ms / roi_ms, 2) if roi_ms else float("inf"),
        "rle_speedup_over_full": round(full_ms / rle_ms, 2) if rle_ms else float("inf"),
    }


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
        attribute=False,
    )
    seg_mask = run_once(
        data_root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
        attribute=False,
    )
    seg_poly = run_once(
        data_root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        input_size=input_size,
        batch_size=batch_size,
        num_workers=num_workers,
        max_batches=max_batches,
        attribute=False,
    )
    mask_ratio = det.samples_per_s / seg_mask.samples_per_s if seg_mask.samples_per_s else float("inf")
    poly_ratio = det.samples_per_s / seg_poly.samples_per_s if seg_poly.samples_per_s else float("inf")
    poly_speedup = seg_poly.samples_per_s / seg_mask.samples_per_s if seg_mask.samples_per_s else float("inf")
    return {
        "detection": asdict(det),
        "instance_segmentation_mask": asdict(seg_mask),
        "instance_segmentation_polygon": asdict(seg_poly),
        "mask_vs_detection_ratio": round(mask_ratio, 3),
        "polygon_vs_detection_ratio": round(poly_ratio, 3),
        "polygon_speedup_over_mask": round(poly_speedup, 3),
        "ratio": round(poly_ratio, 3),
        "rss_ratio": round(seg_poly.peak_worker_rss_mb / det.peak_worker_rss_mb, 3) if det.peak_worker_rss_mb else None,
    }


def write_report(payload: dict[str, Any], out_path: Path) -> Path:
    """Persist a benchmark payload as JSON."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2))
    return out_path
