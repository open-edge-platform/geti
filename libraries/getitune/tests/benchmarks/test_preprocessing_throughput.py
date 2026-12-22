# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Preprocessing throughput and model-boundary benchmarks.

Marked ``benchmark`` so they never run in the default unit-test sweep.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from tests.benchmarks.harness import benchmark_model_boundary, control_experiment, run_once, write_report
from tests.benchmarks.synthetic import DIAGONAL_SWEEP, SweepCell, make_synthetic_coco

from getitune.types import TaskType

if TYPE_CHECKING:
    from tests.benchmarks.harness import RunResult

pytestmark = pytest.mark.benchmark


def _stage_ms(result: RunResult, stage: str) -> float:
    """Total milliseconds attributed to ``stage``, or 0.0 if never recorded."""
    return next((float(r["total_ms"]) for r in result.attribution if r["stage"] == stage), 0.0)


@pytest.mark.parametrize("cell", DIAGONAL_SWEEP, ids=lambda c: c.slug)
def test_synthetic_sweep(
    cell: SweepCell,
    tmp_path_factory: pytest.TempPathFactory,
    benchmark_report_dir: Path,
) -> None:
    """Compare polygon vs dense-mask preprocessing cost across size x instances x vertices."""
    root = make_synthetic_coco(tmp_path_factory.mktemp(cell.slug), cell)
    max_batches = max(1, cell.num_images // 4)
    # Run polygon before dense mask so polygon peak RSS is not inflated by the
    # high-water memory left behind by allocating (N, H, W) dense masks.
    polygon_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="polygon",
        input_size=(cell.image_size, cell.image_size),
        batch_size=4,
        num_workers=0,  # serial ground truth: attribution sums cleanly
        max_batches=max_batches,
    )
    mask_result = run_once(
        root,
        TaskType.INSTANCE_SEGMENTATION,
        annotation_format="mask",
        input_size=(cell.image_size, cell.image_size),
        batch_size=4,
        num_workers=0,
        max_batches=max_batches,
    )
    speedup = (
        round(polygon_result.samples_per_s / mask_result.samples_per_s, 3)
        if mask_result.samples_per_s
        else float("inf")
    )
    write_report(
        {
            "cell": asdict(cell),
            "mask": asdict(mask_result),
            "polygon": asdict(polygon_result),
            "polygon_speedup_over_mask": speedup,
        },
        benchmark_report_dir / f"sweep_{cell.slug}.json",
    )
    # Coverage gate, not a performance gate: polygon attribution should cover
    # >= 80% of wall time; dense masks at 2048x2048x50 spend ~20% freeing giant
    # mask tensors outside the hooks, so allow >= 70% there. Exceeding 105% on
    # either arm catches nested stage double-counting.
    for label, result, min_cov in (("polygon", polygon_result, 0.80), ("mask", mask_result, 0.70)):
        assert min_cov <= result.coverage <= 1.05, (
            f"{label} attribution covers {result.coverage:.0%} of wall time; table={result.attribution}"
        )
        assert _stage_ms(result, "collate") > 0.0, f"{label} collate stage was not recorded"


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
    """The 3-arm control (detection vs dense-mask vs polygon) on real large images.

    Requires ``satellite_building`` (9,665 aerial images, ``size_tier: large``,
    compatible with both ``detection`` and ``instance_segmentation``):

        uv run python -m getitune.benchmark provision --dataset satellite_building
    """
    data_root = Path(pytestconfig.getoption("--data-root")) / "satellite_building"
    if not data_root.exists():
        pytest.skip(f"{data_root} not prepared")

    payload = control_experiment(data_root, input_size=(1024, 1024), batch_size=8, num_workers=8)
    write_report(payload, benchmark_report_dir / "control_experiment.json")

    assert payload["ratio"] > 0.0
