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
from tests.benchmarks.harness import benchmark_model_boundary, control_experiment, run_once, write_report
from tests.benchmarks.synthetic import DIAGONAL_SWEEP, SweepCell, make_synthetic_coco

from getitune.types import TaskType

pytestmark = pytest.mark.benchmark

logger = logging.getLogger(__name__)


@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_synthetic_sweep(
    cell: SweepCell,
    tmp_path_factory: pytest.TempPathFactory,
    benchmark_report_dir: Path,
) -> None:
    """Compare polygon vs dense-mask DataLoader throughput and worker RSS."""
    root = make_synthetic_coco(tmp_path_factory.mktemp(cell.slug), cell)
    max_batches = max(1, cell.num_images // 4)
    # Fixed 1024x1024 target exercises real resizing for 512 and 2048 inputs, and
    # num_workers=2 isolates worker RSS per arm while exercising IPC transfer.
    polygon_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        input_size=(1024, 1024),
        batch_size=4,
        num_workers=2,
        max_batches=max_batches,
    )
    mask_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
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
        "[sweep %s] mask=%.1f samp/s (%.1fMB) | poly=%.1f samp/s (%.1fMB) | speedup=%.2fx | worker_rss_reduction=%sx",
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
            "mask": asdict(mask_result),
            "polygon": asdict(polygon_result),
            "polygon_speedup_over_mask": speedup,
            "worker_rss_reduction_x": rss_reduction,
        },
        benchmark_report_dir / f"sweep_{cell.slug}.json",
    )

    assert polygon_result.annotation_format == "polygon"
    assert mask_result.annotation_format == "mask"
    assert polygon_result.samples_per_s > 0.0
    assert mask_result.samples_per_s > 0.0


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


def test_control_experiment(pytestconfig: pytest.Config, benchmark_report_dir: Path) -> None:
    """3-arm control (detection vs dense-mask vs polygon) on real large images.

    Requires ``satellite_building``:

        uv run python -m getitune.benchmark provision --dataset satellite_building
    """
    data_root = Path(pytestconfig.getoption("--data-root")) / "satellite_building"
    if not data_root.exists():
        pytest.skip(f"{data_root} not prepared")

    payload = control_experiment(data_root, input_size=(1024, 1024), batch_size=8, num_workers=8)
    write_report(payload, benchmark_report_dir / "control_experiment.json")

    assert payload["polygon_speedup_over_mask"] > 0.0
