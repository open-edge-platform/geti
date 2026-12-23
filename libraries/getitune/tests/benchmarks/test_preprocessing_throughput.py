# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Preprocessing throughput and model-boundary benchmarks.

Marked ``benchmark`` so they never run in the default unit-test sweep.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from pathlib import Path

import pytest
from tests.benchmarks.harness import (
    AugmentationProfile,
    benchmark_gpu_augmentation,
    benchmark_gpu_augmentation_dataset,
    benchmark_model_boundary,
    benchmark_ultralytics_collate,
    control_experiment,
    model_boundary_devices,
    run_once,
    write_report,
)
from tests.benchmarks.synthetic import DIAGONAL_SWEEP, SweepCell, make_synthetic_coco

from getitune.config.data import TileConfig
from getitune.types import TaskType

pytestmark = pytest.mark.benchmark

logger = logging.getLogger(__name__)


def _compare_mask_vs_polygon(
    root: Path,
    *,
    cell: SweepCell,
    profile: AugmentationProfile,
    benchmark_report_dir: Path,
    report_name: str,
    input_size: tuple[int, int] = (1024, 1024),
    max_batches: int | None = None,
    tile_config: TileConfig | None = None,
) -> None:
    """Run paired polygon vs dense-mask DataLoader arms and write their comparison report."""
    batch_cap = max(1, cell.num_images // 4) if max_batches is None else max_batches
    # Fixed 1024x1024 target exercises real resizing for 512 and 2048 inputs, and
    # num_workers=2 isolates worker RSS per arm while exercising IPC transfer.
    polygon_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        profile=profile,
        input_size=input_size,
        batch_size=4,
        num_workers=2,
        max_batches=batch_cap,
        tile_config=tile_config,
    )
    mask_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
        profile=profile,
        input_size=input_size,
        batch_size=4,
        num_workers=2,
        max_batches=batch_cap,
        tile_config=tile_config,
    )
    speedup = (
        round(polygon_result.samples_per_s / mask_result.samples_per_s, 3)
        if mask_result.samples_per_s
        else float("inf")
    )
    rss_reduction = (
        round(mask_result.peak_worker_rss_mb / polygon_result.peak_worker_rss_mb, 2)
        if polygon_result.peak_worker_rss_mb
        else None
    )
    tag = "tiling" if tile_config is not None else profile
    logger.info(
        "[%s %s] mask=%.1f samp/s (%.1fMB) | poly=%.1f samp/s (%.1fMB) | speedup=%.2fx | worker_rss_reduction=%sx",
        tag,
        cell.slug,
        mask_result.samples_per_s,
        mask_result.peak_worker_rss_mb,
        polygon_result.samples_per_s,
        polygon_result.peak_worker_rss_mb,
        speedup,
        rss_reduction,
    )
    write_report(
        {
            "cell": asdict(cell),
            "profile": tag,
            "mask": asdict(mask_result),
            "polygon": asdict(polygon_result),
            "polygon_speedup_over_mask": speedup,
            "worker_rss_reduction_x": rss_reduction,
        },
        benchmark_report_dir / report_name,
    )

    assert polygon_result.annotation_format == "polygon"
    assert mask_result.annotation_format == "mask"
    assert polygon_result.samples_per_s > 0.0
    assert mask_result.samples_per_s > 0.0


@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_synthetic_sweep(
    cell: SweepCell,
    tmp_path_factory: pytest.TempPathFactory,
    benchmark_report_dir: Path,
) -> None:
    """Compare polygon vs dense-mask DataLoader throughput and worker RSS (minimal profile)."""
    root = make_synthetic_coco(tmp_path_factory.mktemp(cell.slug), cell)
    _compare_mask_vs_polygon(
        root,
        cell=cell,
        profile="minimal",
        benchmark_report_dir=benchmark_report_dir,
        report_name=f"sweep_{cell.slug}.json",
    )


@pytest.mark.parametrize("profile", ["crop_zoom", "mosaic"])
def test_augmentation_profiles(
    profile: AugmentationProfile,
    tmp_path_factory: pytest.TempPathFactory,
    benchmark_report_dir: Path,
) -> None:
    """Compare recipe-faithful heavy CPU augmentation profiles (RF-DETR crop/zoom, YOLO/RTMDet mosaic)."""
    cell = DIAGONAL_SWEEP[1]  # 1024x1024, n=10, v=20 — representative without OOMing CachedMosaic on masks.
    root = make_synthetic_coco(tmp_path_factory.mktemp(f"{profile}_{cell.slug}"), cell)
    _compare_mask_vs_polygon(
        root,
        cell=cell,
        profile=profile,
        benchmark_report_dir=benchmark_report_dir,
        report_name=f"profile_{profile}_{cell.slug}.json",
    )


@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_gpu_augmentation_pipeline(cell: SweepCell, benchmark_report_dir: Path) -> None:
    """Compare Kornia GPUAugmentationPipeline batch latency for dense masks vs polygons."""
    report = benchmark_gpu_augmentation(
        image_size=cell.image_size,
        instances=cell.instances,
        vertices=cell.vertices,
    )
    write_report(report, benchmark_report_dir / f"gpu_aug_{cell.slug}.json")

    assert report["mask_batch_ms"] > 0.0
    assert report["polygon_batch_ms"] > 0.0


@pytest.mark.parametrize("device", model_boundary_devices())
@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_model_boundary_rasterization(cell: SweepCell, device: str, benchmark_report_dir: Path) -> None:
    """Compare full-canvas rasterize vs RoI rasterize_crop vs direct RLEMasks.from_polygons."""
    report = benchmark_model_boundary(
        image_size=cell.image_size,
        instances=cell.instances,
        vertices=cell.vertices,
        device=device,
    )
    write_report(report, benchmark_report_dir / f"model_boundary_{cell.slug}_{device}.json")

    assert report["full_canvas_rasterize_ms"] > 0.0
    assert report["roi_rasterize_crop_ms"] > 0.0
    assert report["direct_rle_from_polygons_ms"] > 0.0


def test_tiling_throughput(
    tmp_path_factory: pytest.TempPathFactory,
    benchmark_report_dir: Path,
) -> None:
    """Compare polygon vs dense-mask DataLoader throughput and worker RSS under high-res tiling."""
    cell = SweepCell(image_size=2048, instances=200, vertices=40, num_images=2)
    root = make_synthetic_coco(tmp_path_factory.mktemp(f"tiling_{cell.slug}"), cell)
    tile_config = TileConfig(enable_tiler=True, tile_size=(400, 400), overlap=0.2)
    _compare_mask_vs_polygon(
        root,
        cell=cell,
        profile="minimal",
        benchmark_report_dir=benchmark_report_dir,
        report_name=f"tiling_{cell.slug}.json",
        input_size=(512, 512),
        max_batches=16,
        tile_config=tile_config,
    )


@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_ultralytics_collate(cell: SweepCell, benchmark_report_dir: Path) -> None:
    """Compare Ultralytics instance_seg_collate_fn on dense masks vs proto-resolution polygons."""
    report = benchmark_ultralytics_collate(
        image_size=cell.image_size,
        instances=cell.instances,
        vertices=cell.vertices,
    )
    write_report(report, benchmark_report_dir / f"ultralytics_collate_{cell.slug}.json")

    assert report["mask_collate_ms"] > 0.0
    assert report["polygon_collate_ms"] > 0.0


def test_gpu_augmentation_real_dataset(
    benchmark_dataset: Path,
    benchmark_max_batches: int | None,
    benchmark_report_dir: Path,
) -> None:
    """Compare Kornia GPUAugmentationPipeline (H2D + aug + peak VRAM) on a real dataset."""
    report = benchmark_gpu_augmentation_dataset(
        benchmark_dataset,
        input_size=(1024, 1024),
        batch_size=4,
        max_batches=benchmark_max_batches,
    )
    write_report(report, benchmark_report_dir / f"gpu_aug_dataset_{benchmark_dataset.name}.json")

    assert report["mask_h2d_plus_aug_ms"] > 0.0
    assert report["polygon_h2d_plus_aug_ms"] > 0.0


def test_control_experiment(
    benchmark_dataset: Path,
    benchmark_max_batches: int | None,
    benchmark_report_dir: Path,
) -> None:
    """3-arm control (detection vs dense-mask vs polygon) on a real dataset."""
    payload = control_experiment(
        benchmark_dataset,
        input_size=(1024, 1024),
        batch_size=8,
        num_workers=8,
        max_batches=benchmark_max_batches,
    )
    write_report(payload, benchmark_report_dir / f"control_experiment_{benchmark_dataset.name}.json")

    assert payload["polygon_speedup_over_mask"] > 0.0
