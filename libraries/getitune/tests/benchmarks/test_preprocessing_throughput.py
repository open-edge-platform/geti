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
    control_experiment,
    run_once,
    write_report,
)
from tests.benchmarks.synthetic import DIAGONAL_SWEEP, SweepCell, make_synthetic_coco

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
) -> None:
    """Run paired polygon vs dense-mask DataLoader arms and write their comparison report."""
    max_batches = max(1, cell.num_images // 4)
    # Fixed 1024x1024 target exercises real resizing for 512 and 2048 inputs, and
    # num_workers=2 isolates worker RSS per arm while exercising IPC transfer.
    polygon_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        profile=profile,
        input_size=(1024, 1024),
        batch_size=4,
        num_workers=2,
        max_batches=max_batches,
    )
    mask_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
        profile=profile,
        input_size=(1024, 1024),
        batch_size=4,
        num_workers=2,
        max_batches=max_batches,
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
    logger.info(
        "[%s %s] mask=%.1f samp/s (%.1fMB) | poly=%.1f samp/s (%.1fMB) | speedup=%.2fx | worker_rss_reduction=%sx",
        profile,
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
            "profile": profile,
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


@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_model_boundary_rasterization(cell: SweepCell, benchmark_report_dir: Path) -> None:
    """Compare full-canvas rasterize vs RoI rasterize_crop vs direct RLEMasks.from_polygons."""
    report = benchmark_model_boundary(
        image_size=cell.image_size,
        instances=cell.instances,
        vertices=cell.vertices,
    )
    write_report(report, benchmark_report_dir / f"model_boundary_{cell.slug}.json")

    assert report["full_canvas_rasterize_ms"] > 0.0
    assert report["roi_rasterize_crop_ms"] > 0.0
    assert report["direct_rle_from_polygons_ms"] > 0.0


def _resolve_real_dataset(pytestconfig: pytest.Config) -> Path:
    """Resolve a real dataset path from ``--data-root`` (direct dataset dir or ``<root>/satellite_building``)."""
    root = Path(pytestconfig.getoption("--data-root"))
    satellite = root / "satellite_building"
    if satellite.exists():
        return satellite
    if root.exists() and root != Path("data"):
        return root
    pytest.skip(f"Real dataset not found at {satellite} (pass --data-root /path/to/dataset)")


def test_gpu_augmentation_real_dataset(pytestconfig: pytest.Config, benchmark_report_dir: Path) -> None:
    """Compare Kornia GPUAugmentationPipeline (H2D + aug + peak VRAM) on a real dataset from ``--data-root``."""
    data_root = _resolve_real_dataset(pytestconfig)
    report = benchmark_gpu_augmentation_dataset(data_root, input_size=(1024, 1024), batch_size=4)
    write_report(report, benchmark_report_dir / f"gpu_aug_dataset_{data_root.name}.json")

    assert report["mask_h2d_plus_aug_ms"] > 0.0
    assert report["polygon_h2d_plus_aug_ms"] > 0.0


def test_control_experiment(pytestconfig: pytest.Config, benchmark_report_dir: Path) -> None:
    """3-arm control (detection vs dense-mask vs polygon) on a real dataset from ``--data-root``."""
    data_root = _resolve_real_dataset(pytestconfig)
    payload = control_experiment(data_root, input_size=(1024, 1024), batch_size=8, num_workers=8)
    write_report(payload, benchmark_report_dir / "control_experiment.json")

    assert payload["polygon_speedup_over_mask"] > 0.0
