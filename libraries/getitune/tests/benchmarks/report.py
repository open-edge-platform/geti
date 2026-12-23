# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Render preprocessing benchmark JSON reports as Markdown tables (with optional baseline diff).

Usage::

    python -m tests.benchmarks.report /tmp/getitune-bench
    python -m tests.benchmarks.report /tmp/bench-after --baseline /tmp/bench-before
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _resolve_dir(path: Path) -> Path:
    """Accept either an ``--output-root`` or its ``preprocessing/`` subdirectory."""
    sub = path / "preprocessing"
    return sub if sub.is_dir() else path


def _load_reports(report_dir: Path) -> dict[str, dict[str, Any]]:
    """Load all JSON benchmark reports from ``report_dir`` keyed by stem."""
    root = _resolve_dir(report_dir)
    if not root.is_dir():
        msg = f"Report directory not found: {root}"
        raise FileNotFoundError(msg)
    return {p.stem: json.loads(p.read_text()) for p in sorted(root.glob("*.json"))}


def _fmt_vram(mask_mb: float | None, poly_mb: float | None) -> str:
    if mask_mb is None or poly_mb is None:
        return "n/a"
    return f"{mask_mb:.1f} -> {poly_mb:.1f} MB"


def _fmt_table(title: str, headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return ""
    lines = [
        f"### {title}",
        "",
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
        *["| " + " | ".join(r) + " |" for r in rows],
        "",
    ]
    return "\n".join(lines)


def _primary_metric(stem: str, data: dict[str, Any]) -> tuple[str, float] | None:
    """Return ``(label, value)`` for the headline metric of a report artifact."""
    if stem.startswith(("sweep_", "profile_", "tiling_")):
        return ("poly samp/s", float(data["polygon"]["samples_per_s"]))
    if stem.startswith("gpu_aug_dataset_"):
        return ("poly h2d+aug ms", float(data["polygon_h2d_plus_aug_ms"]))
    if stem.startswith("gpu_aug_"):
        return ("poly aug ms", float(data["polygon_batch_ms"]))
    if stem.startswith("model_boundary_"):
        return ("roi crop ms", float(data["roi_rasterize_crop_ms"]))
    if stem.startswith("ultralytics_collate_"):
        return ("poly collate ms", float(data["polygon_collate_ms"]))
    if stem.startswith("control_experiment_"):
        return ("poly samp/s", float(data["instance_segmentation_polygon"]["samples_per_s"]))
    return None


def render_markdown(report_dir: Path, baseline_dir: Path | None = None) -> str:
    """Render all JSON benchmark reports in ``report_dir`` as Markdown tables."""
    reports = _load_reports(report_dir)
    sections: list[str] = []

    loader_rows: list[list[str]] = []
    for stem, d in reports.items():
        if stem.startswith(("sweep_", "profile_", "tiling_")):
            loader_rows.append(
                [
                    stem,
                    f"{d['mask']['samples_per_s']:.1f}",
                    f"{d['polygon']['samples_per_s']:.1f}",
                    f"{d['polygon_speedup_over_mask']:.2f}x",
                    f"{d['mask']['peak_worker_rss_mb']:.1f}",
                    f"{d['polygon']['peak_worker_rss_mb']:.1f}",
                    f"{d['worker_rss_reduction_x']}x" if d.get("worker_rss_reduction_x") else "n/a",
                ]
            )
    sections.append(
        _fmt_table(
            "CPU DataLoader (Sweep, Profiles & Tiling)",
            ["Benchmark", "Mask (samp/s)", "Poly (samp/s)", "Speedup", "Mask RSS (MB)", "Poly RSS (MB)", "RSS Red."],
            loader_rows,
        )
    )

    gpu_rows: list[list[str]] = []
    for stem, d in reports.items():
        if stem.startswith("gpu_aug_dataset_"):
            gpu_rows.append(
                [
                    f"{stem} ({d['measured_batches']}/{d['total_batches']}b)",
                    str(d["device"]),
                    f"{d['mask_h2d_plus_aug_ms']:.2f}",
                    f"{d['polygon_h2d_plus_aug_ms']:.2f}",
                    f"{d['polygon_speedup_over_mask']:.2f}x",
                    f"{d['mask_mean_batch_mb']:.3f} -> {d['polygon_mean_batch_mb']:.4f}",
                    _fmt_vram(d.get("mask_peak_vram_mb"), d.get("polygon_peak_vram_mb")),
                ]
            )
        elif stem.startswith("gpu_aug_"):
            gpu_rows.append(
                [
                    stem,
                    str(d["device"]),
                    f"{d['mask_batch_ms']:.2f}",
                    f"{d['polygon_batch_ms']:.2f}",
                    f"{d['polygon_speedup_over_mask']:.2f}x",
                    f"{d['mask_batch_mb']:.2f} -> {d['polygon_batch_mb']:.4f}",
                    _fmt_vram(d.get("mask_peak_vram_mb"), d.get("polygon_peak_vram_mb")),
                ]
            )
    sections.append(
        _fmt_table(
            "Kornia GPU Augmentation",
            ["Benchmark", "Device", "Mask (ms)", "Poly (ms)", "Speedup", "Payload MB", "Peak VRAM"],
            gpu_rows,
        )
    )

    boundary_rows: list[list[str]] = []
    for stem, d in reports.items():
        if stem.startswith("model_boundary_"):
            boundary_rows.append(
                [
                    f"{d['image_size']}x{d['image_size']} n={d['instances']} v={d['vertices']}",
                    str(d["device"]),
                    f"{d['full_canvas_rasterize_ms']:.3f} ms ({d['full_canvas_dense_mb']:.2f} MB)",
                    f"{d['roi_rasterize_crop_ms']:.3f} ms ({d['roi_target_mb']:.3f} MB)",
                    f"{d['direct_rle_from_polygons_ms']:.3f} ms",
                    f"{d['roi_speedup_over_full']:.2f}x",
                    f"{d['rle_speedup_over_full']:.2f}x",
                ]
            )
    sections.append(
        _fmt_table(
            "Model-Boundary Materialization",
            ["Cell", "Device", "Full Canvas", "RoI Crop", "Direct RLE", "RoI vs Full", "RLE vs Full"],
            boundary_rows,
        )
    )

    ultra_rows: list[list[str]] = []
    for stem, d in reports.items():
        if stem.startswith("ultralytics_collate_"):
            ultra_rows.append(
                [
                    f"{d['image_size']}x{d['image_size']} n={d['instances']} v={d['vertices']}",
                    f"{d['mask_collate_ms']:.2f}",
                    f"{d['polygon_collate_ms']:.2f}",
                    f"{d['polygon_speedup_over_mask']:.2f}x",
                    f"{d['mask_input_mb']:.2f} -> {d['polygon_input_mb']:.4f}",
                    f"{d['mask_output_mb']:.2f} -> {d['polygon_output_mb']:.2f}",
                ]
            )
    sections.append(
        _fmt_table(
            "Ultralytics Collate (Proto Resolution)",
            ["Cell", "Mask (ms)", "Poly (ms)", "Speedup", "Input MB", "Output MB"],
            ultra_rows,
        )
    )

    control_rows: list[list[str]] = []
    for stem, d in reports.items():
        if stem.startswith("control_experiment_"):
            det = d["detection"]
            mask = d["instance_segmentation_mask"]
            poly = d["instance_segmentation_polygon"]
            control_rows.append(
                [
                    stem.removeprefix("control_experiment_"),
                    f"{det['samples_per_s']:.1f}",
                    f"{mask['samples_per_s']:.1f} ({mask['peak_worker_rss_mb']:.1f} MB)",
                    f"{poly['samples_per_s']:.1f} ({poly['peak_worker_rss_mb']:.1f} MB)",
                    f"{d['polygon_speedup_over_mask']:.2f}x",
                    f"{d['worker_rss_reduction_x']}x" if d.get("worker_rss_reduction_x") else "n/a",
                ]
            )
    sections.append(
        _fmt_table(
            "3-Arm Real-Dataset Control",
            ["Dataset", "Det (samp/s)", "Mask (samp/s / RSS)", "Poly (samp/s / RSS)", "Poly/Mask", "RSS Red."],
            control_rows,
        )
    )

    if baseline_dir is not None:
        baseline = _load_reports(baseline_dir)
        diff_rows: list[list[str]] = []
        for stem, cur in reports.items():
            if stem not in baseline:
                continue
            cur_m = _primary_metric(stem, cur)
            base_m = _primary_metric(stem, baseline[stem])
            if cur_m is None or base_m is None or base_m[1] == 0:
                continue
            label, cur_v = cur_m
            _, base_v = base_m
            pct = ((cur_v - base_v) / base_v) * 100.0
            diff_rows.append([stem, label, f"{base_v:.3f}", f"{cur_v:.3f}", f"{pct:+.1f}%"])
        sections.append(
            _fmt_table(
                "Delta vs Baseline",
                ["Benchmark", "Metric", "Baseline", "Current", "Delta"],
                diff_rows,
            )
        )

    return "\n".join(s for s in sections if s)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for printing Markdown summaries of preprocessing benchmark runs."""
    parser = argparse.ArgumentParser(description="Summarize preprocessing benchmark JSON reports as Markdown.")
    parser.add_argument("report_dir", type=Path, help="Benchmark output root or preprocessing/ directory.")
    parser.add_argument("--baseline", type=Path, default=None, help="Optional baseline report directory for diffing.")
    args = parser.parse_args(argv)
    sys.stdout.write(render_markdown(args.report_dir, baseline_dir=args.baseline))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
