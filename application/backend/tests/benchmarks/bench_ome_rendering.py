# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Reproducible benchmark harness for OME-TIFF display rendering and caching.

Run from ``application/backend/`` via::

    just bench-ome
    just bench-ome -- --size 4096 --runs 5 --output-json results.json
    just bench-ome -- --input /path/to/real.ome.tif --runs 5
    just bench-ome -- --size 4096 --compare baseline.json

Notes on methodology:
    - Uses ``time.perf_counter_ns()`` for monotonic, nanosecond-resolution timing.
    - Runs explicit warmup iterations before measurement so OS page cache, library
      dispatch tables, and cache structures reflect steady-state interactive use.
    - Runs ``gc.collect()`` outside the timed region before every measured sample so
      cyclic garbage from prior iterations does not randomly spike a later sample.
    - Reports robust statistics (median, IQR, p95, min, max) alongside TTFB for
      streamed PNG responses and full hardware/library provenance metadata.

When to use ``--compare <baseline.json>``:
    - Before and after rendering, decoding, or caching changes on the same machine
      to verify speedups and catch regressions across all scenarios.
    - After upgrading Python or core imaging dependencies (NumPy, Pillow, tifffile,
      zarr) to measure runtime impact.
    - When comparing different hardware, cache budgets (``--cache-mb``), or TIFF
      layouts (``--tile-size``, ``--compression``, or real ``--input`` files).
"""

from __future__ import annotations

import argparse
import dataclasses
import gc
import json
import os
import platform
import statistics
import subprocess  # nosec B404
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any, Literal
from unittest.mock import MagicMock
from uuid import uuid4

import numpy as np
import psutil
import tifffile
from loguru import logger

from app.models import MediaStorage, OmeImageInfo, Region
from app.models.ome import OmeChannelSettings
from app.services.ome.cache import OmeRenderCache, OmeRenderCacheConfig
from app.services.ome.ome_tiff_reader import OmeTiffReader
from app.services.ome.rendering import OmeRenderingService, parse_channel_override

_NS_PER_MS = 1_000_000.0
_MIB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class BenchmarkConfig:
    """Configuration controlling synthetic fixture generation and timing runs."""

    size: int = 4096
    channels: int = 4
    z_planes: int = 4
    tile_size: int = 256
    compression: Literal["zlib", "lzw", "none"] = "zlib"
    dtype: Literal["uint16", "uint8"] = "uint16"
    preview_size: int = 1024
    region_size: int = 1024
    cache_mb: int = 256
    warmup: int = 1
    runs: int = 5
    seed: int = 42
    input_path: Path | None = None


@dataclass(frozen=True, slots=True)
class FixtureInfo:
    """Metadata describing the OME-TIFF image used for benchmarking."""

    source: Literal["synthetic", "file"]
    filename: str
    disk_bytes: int
    width: int
    height: int
    size_c: int
    size_z: int
    size_t: int
    pixel_type: str
    tile_size: int | None
    compression: str


@dataclass(frozen=True, slots=True)
class ScenarioStats:
    """Aggregated timing and payload metrics for one benchmark scenario."""

    name: str
    label: str
    mode: Literal["uncached", "cached"]
    output_format: Literal["none", "png", "jpeg"]
    runs: int
    samples_ms: list[float]
    median_ms: float
    mean_ms: float
    iqr_ms: float
    p95_ms: float
    min_ms: float
    max_ms: float
    ttfb_median_ms: float | None = None
    payload_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class SampleMeasurement:
    """Single timed iteration output."""

    total_ms: float
    ttfb_ms: float | None = None
    payload_bytes: int | None = None


def _detect_cpu_model() -> str:
    """Return a human-readable CPU model string across macOS, Linux, and Windows."""
    system = platform.system()
    if system == "Darwin":
        try:
            proc = subprocess.run(  # nosec B603 B607
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                check=True,
                capture_output=True,
                text=True,
                timeout=2,
            )
            if proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    elif system == "Linux":
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.is_file():
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    _, _, value = line.partition(":")
                    if value.strip():
                        return value.strip()
    return platform.processor() or platform.machine() or "unknown"


def _package_ver(name: str) -> str:
    """Return installed distribution version or ``'unknown'``."""
    try:
        return package_version(name)
    except PackageNotFoundError:
        return "unknown"


def _git_short_sha() -> str | None:
    """Return the current git HEAD short SHA if available."""
    try:
        proc = subprocess.run(  # nosec B603 B607
            ["git", "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        return proc.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def collect_environment() -> dict[str, Any]:
    """Collect hardware, OS, Python, and imaging library versions for reproducibility."""
    mem = psutil.virtual_memory()
    return {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "git_sha": _git_short_sha(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_model": _detect_cpu_model(),
        "cpu_physical_cores": psutil.cpu_count(logical=False),
        "cpu_logical_cores": psutil.cpu_count(logical=True),
        "ram_total_gib": round(mem.total / (1024**3), 2),
        "python": platform.python_version(),
        "packages": {
            "numpy": _package_ver("numpy"),
            "pillow": _package_ver("pillow"),
            "tifffile": _package_ver("tifffile"),
            "zarr": _package_ver("zarr"),
        },
    }


def _generate_fluorescence_plane(rng: np.random.Generator, size: int, max_val: int, dtype: np.dtype[Any]) -> np.ndarray:
    """Generate a realistic sparse fluorescence microscopy plane with puncta and mild read noise."""
    # Sparse dark background + bright cell-like spots keeps zlib/JPEG compression ratios
    # representative of real microscopy OME-TIFFs rather than incompressible white noise.
    scale = max_val / 65535.0
    plane = rng.normal(loc=420.0 * scale, scale=80.0 * scale, size=(size, size)).astype(np.float32)

    grid_n = max(64, size // 16)
    coarse = rng.random((grid_n, grid_n), dtype=np.float32)
    spot_mask = (coarse > 0.94).astype(np.float32) * rng.uniform(12000.0, 48000.0, size=(grid_n, grid_n)).astype(
        np.float32
    )
    spot_mask *= scale
    repeat = max(1, size // grid_n)
    spots = np.repeat(np.repeat(spot_mask, repeat, axis=0), repeat, axis=1)[:size, :size]
    plane += spots
    np.clip(plane, 0, max_val, out=plane)
    return plane.astype(dtype)


def create_synthetic_fixture(directory: Path, config: BenchmarkConfig) -> Path:
    """Write a deterministic synthetic multi-channel/Z OME-TIFF fixture to ``directory``."""
    rng = np.random.default_rng(config.seed)
    np_dtype = np.dtype(config.dtype)
    max_val = int(np.iinfo(np_dtype).max)
    data = np.empty((config.z_planes, config.channels, config.size, config.size), dtype=np_dtype)
    for z_idx in range(config.z_planes):
        for c_idx in range(config.channels):
            data[z_idx, c_idx] = _generate_fluorescence_plane(rng, config.size, max_val, np_dtype)

    path = directory / f"synthetic_{config.size}x{config.size}_{config.channels}c_{config.z_planes}z.ome.tif"
    write_kwargs: dict[str, Any] = {
        "ome": True,
        "metadata": {"axes": "ZCYX"},
    }
    if config.tile_size > 0:
        write_kwargs["tile"] = (config.tile_size, config.tile_size)
    if config.compression != "none":
        write_kwargs["compression"] = config.compression
    tifffile.imwrite(path, data, **write_kwargs)
    del data
    gc.collect()
    return path


def _percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Compute linear-interpolated percentile on an already-sorted non-empty sequence."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lower = int(rank)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = rank - lower
    return sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight


def _summarize(
    name: str,
    label: str,
    mode: Literal["uncached", "cached"],
    output_format: Literal["none", "png", "jpeg"],
    measurements: Sequence[SampleMeasurement],
) -> ScenarioStats:
    """Aggregate raw per-iteration measurements into robust summary statistics."""
    totals = sorted(sample.total_ms for sample in measurements)
    q1 = _percentile(totals, 25.0)
    q3 = _percentile(totals, 75.0)
    ttfbs = [sample.ttfb_ms for sample in measurements if sample.ttfb_ms is not None]
    payload = next((sample.payload_bytes for sample in measurements if sample.payload_bytes is not None), None)
    return ScenarioStats(
        name=name,
        label=label,
        mode=mode,
        output_format=output_format,
        runs=len(measurements),
        samples_ms=[round(sample.total_ms, 3) for sample in measurements],
        median_ms=round(statistics.median(totals), 3),
        mean_ms=round(statistics.fmean(totals), 3),
        iqr_ms=round(q3 - q1, 3),
        p95_ms=round(_percentile(totals, 95.0), 3),
        min_ms=round(totals[0], 3),
        max_ms=round(totals[-1], 3),
        ttfb_median_ms=round(statistics.median(ttfbs), 3) if ttfbs else None,
        payload_bytes=payload,
    )


def _measure(fn: Callable[[], SampleMeasurement], *, warmup: int, runs: int) -> list[SampleMeasurement]:
    """Run ``warmup`` unmeasured calls followed by ``runs`` GC-isolated measurements."""
    for _ in range(warmup):
        fn()
    results: list[SampleMeasurement] = []
    for _ in range(runs):
        gc.collect()
        results.append(fn())
    return results


def _build_service(info: OmeImageInfo, storage: MediaStorage, *, cache: OmeRenderCache | None) -> OmeRenderingService:
    """Build an ``OmeRenderingService`` backed by real disk I/O with an empty view repository."""
    media_service = MagicMock()
    media_service.get_ome_image_info.return_value = info
    media_service.get_media_storage.return_value = storage
    service = OmeRenderingService(media_service, cache=cache)

    def _empty_repo(_project_id: object) -> MagicMock:
        repo = MagicMock()
        repo.get_by_id.return_value = None
        return repo

    service._repository = _empty_repo  # type: ignore[method-assign]
    return service


def _make_overrides(channel_count: int, max_val: int, steps: int = 12) -> list[OmeChannelSettings]:
    """Build distinct window/color overrides around a realistic contrast range for slider scrubbing."""
    colors = ("FF0000", "00FF00", "0000FF", "FFFFFF", "00FFFF", "FF00FF")
    active = max(1, channel_count)
    overrides: list[OmeChannelSettings] = []
    # Vary the upper bound smoothly (like dragging the max-contrast slider) so every step
    # exercises full re-windowing/compositing without toggling the entire background noise floor.
    low = max(1, int(max_val * 0.005))
    base_high = max(low + steps + 1, int(max_val * 0.70))
    step_delta = max(1, int(max_val * 0.015))
    for step in range(steps):
        high = min(max_val, base_high + step * step_delta)
        entries = [f"{ch}|{low}:{high}${colors[ch % len(colors)]}" for ch in range(active)]
        overrides.append(parse_channel_override(",".join(entries)))
    return overrides


class _BenchmarkRunner:
    """Executes all uncached and cached OME display rendering benchmark scenarios."""

    def __init__(self, info: OmeImageInfo, storage: MediaStorage, config: BenchmarkConfig) -> None:
        self.info = info
        self.storage = storage
        self.config = config
        self.project_id = uuid4()
        self.media_id = uuid4()
        self.uncached = _build_service(info, storage, cache=None)
        self.cache = OmeRenderCache(
            OmeRenderCacheConfig(
                max_pixel_bytes=config.cache_mb * _MIB,
                enable_cleanup_thread=False,
            )
        )
        self.cached = _build_service(info, storage, cache=self.cache)
        max_val = 255 if info.pixel_type == "uint8" else 65535
        self.active_channels = min(3, info.size_c)
        self.overrides_3ch = _make_overrides(self.active_channels, max_val)
        self.overrides_4ch = _make_overrides(min(4, info.size_c), max_val)
        self._override_cursor = 0

    def close(self) -> None:
        """Release cached handles and arrays."""
        self.cache.close()

    def _next_override(self, pool: Sequence[OmeChannelSettings]) -> OmeChannelSettings:
        override = pool[self._override_cursor % len(pool)]
        self._override_cursor += 1
        return override

    def _time_resolve(self, service: OmeRenderingService) -> SampleMeasurement:
        start_ns = time.perf_counter_ns()
        service.resolve_render(self.project_id, self.media_id, z=0, t=0)
        elapsed_ms = (time.perf_counter_ns() - start_ns) / _NS_PER_MS
        return SampleMeasurement(total_ms=elapsed_ms)

    def _time_stream_png(
        self,
        service: OmeRenderingService,
        overrides: Sequence[OmeChannelSettings],
        *,
        z: int = 0,
        max_size: int | None = None,
        region: Region | None = None,
    ) -> SampleMeasurement:
        override = self._next_override(overrides)
        start_ns = time.perf_counter_ns()
        selection = service.resolve_render(
            self.project_id,
            self.media_id,
            z=z,
            t=0,
            override=override,
            max_size=max_size,
            region=region,
            output_format="png",
        )
        chunks = service.stream_render(selection)
        first = next(chunks, b"")
        ttfb_ms = (time.perf_counter_ns() - start_ns) / _NS_PER_MS
        payload = len(first) + sum(len(chunk) for chunk in chunks)
        total_ms = (time.perf_counter_ns() - start_ns) / _NS_PER_MS
        return SampleMeasurement(total_ms=total_ms, ttfb_ms=ttfb_ms, payload_bytes=payload)

    def _time_jpeg(
        self,
        service: OmeRenderingService,
        overrides: Sequence[OmeChannelSettings],
        *,
        z: int = 0,
        max_size: int | None = None,
        region: Region | None = None,
    ) -> SampleMeasurement:
        override = self._next_override(overrides)
        start_ns = time.perf_counter_ns()
        selection = service.resolve_render(
            self.project_id,
            self.media_id,
            z=z,
            t=0,
            override=override,
            max_size=max_size,
            region=region,
            output_format="jpeg",
        )
        payload = len(service.render(selection))
        total_ms = (time.perf_counter_ns() - start_ns) / _NS_PER_MS
        return SampleMeasurement(total_ms=total_ms, payload_bytes=payload)

    def _run_4th_channel_cached_miss(self) -> list[SampleMeasurement]:
        """Measure enabling a 4th channel when 3 channels are cached and only channel 3 misses."""
        samples: list[SampleMeasurement] = []
        total_trials = self.config.warmup + self.config.runs
        for trial in range(total_trials):
            trial_cache = OmeRenderCache(
                OmeRenderCacheConfig(max_pixel_bytes=self.config.cache_mb * _MIB, enable_cleanup_thread=False)
            )
            try:
                svc = _build_service(self.info, self.storage, cache=trial_cache)
                pre_sel = svc.resolve_render(
                    self.project_id, self.media_id, z=0, t=0, override=self.overrides_3ch[0], output_format="png"
                )
                for _ in svc.stream_render(pre_sel):
                    pass
                gc.collect()
                measurement = self._time_stream_png(svc, self.overrides_4ch, z=0)
                if trial >= self.config.warmup:
                    samples.append(measurement)
            finally:
                trial_cache.close()
        return samples

    def run_all(self) -> list[ScenarioStats]:
        """Execute all configured benchmark scenarios and return summary statistics."""
        warmup = self.config.warmup
        runs = self.config.runs
        ch_label = f"{self.active_channels} ch"
        results: list[ScenarioStats] = [
            _summarize(
                "304_revalidation_uncached",
                "304 revalidation (no saved view)",
                "uncached",
                "none",
                _measure(lambda: self._time_resolve(self.uncached), warmup=warmup, runs=runs),
            ),
            _summarize(
                "304_revalidation_cached",
                "304 revalidation (no saved view)",
                "cached",
                "none",
                _measure(lambda: self._time_resolve(self.cached), warmup=warmup, runs=runs),
            ),
            _summarize(
                "full_plane_png_uncached",
                f"Full plane slider scrub ({self.info.size_x}x{self.info.size_y}, {ch_label})",
                "uncached",
                "png",
                _measure(lambda: self._time_stream_png(self.uncached, self.overrides_3ch), warmup=warmup, runs=runs),
            ),
            _summarize(
                "full_plane_png_cached",
                f"Full plane slider scrub ({self.info.size_x}x{self.info.size_y}, {ch_label})",
                "cached",
                "png",
                _measure(lambda: self._time_stream_png(self.cached, self.overrides_3ch), warmup=warmup, runs=runs),
            ),
            _summarize(
                "full_plane_jpeg_cached",
                f"Full plane slider scrub ({self.info.size_x}x{self.info.size_y}, {ch_label})",
                "cached",
                "jpeg",
                _measure(lambda: self._time_jpeg(self.cached, self.overrides_3ch), warmup=warmup, runs=runs),
            ),
        ]

        if self.info.size_c >= 4:
            results.extend(
                [
                    _summarize(
                        "enable_4th_channel_uncached",
                        f"Enable 4th channel ({self.info.size_x}x{self.info.size_y}, 4 ch)",
                        "uncached",
                        "png",
                        _measure(
                            lambda: self._time_stream_png(self.uncached, self.overrides_4ch), warmup=warmup, runs=runs
                        ),
                    ),
                    _summarize(
                        "enable_4th_channel_cached",
                        f"Enable 4th channel ({self.info.size_x}x{self.info.size_y}, 3/4 hit)",
                        "cached",
                        "png",
                        self._run_4th_channel_cached_miss(),
                    ),
                ]
            )

        preview_size = min(self.config.preview_size, max(self.info.size_x, self.info.size_y))
        if preview_size < max(self.info.size_x, self.info.size_y):
            results.extend(
                [
                    _summarize(
                        "preview_png_uncached",
                        f"Preview max_size={preview_size} scrub ({ch_label})",
                        "uncached",
                        "png",
                        _measure(
                            lambda: self._time_stream_png(self.uncached, self.overrides_3ch, max_size=preview_size),
                            warmup=warmup,
                            runs=runs,
                        ),
                    ),
                    _summarize(
                        "preview_png_cached",
                        f"Preview max_size={preview_size} scrub ({ch_label})",
                        "cached",
                        "png",
                        _measure(
                            lambda: self._time_stream_png(self.cached, self.overrides_3ch, max_size=preview_size),
                            warmup=warmup,
                            runs=runs,
                        ),
                    ),
                    _summarize(
                        "preview_jpeg_cached",
                        f"Preview max_size={preview_size} scrub ({ch_label})",
                        "cached",
                        "jpeg",
                        _measure(
                            lambda: self._time_jpeg(self.cached, self.overrides_3ch, max_size=preview_size),
                            warmup=warmup,
                            runs=runs,
                        ),
                    ),
                ]
            )

        reg_w = min(self.config.region_size, self.info.size_x)
        reg_h = min(self.config.region_size, self.info.size_y)
        if reg_w < self.info.size_x or reg_h < self.info.size_y:
            viewport = Region(
                x=(self.info.size_x - reg_w) // 2,
                y=(self.info.size_y - reg_h) // 2,
                width=reg_w,
                height=reg_h,
            )
            results.extend(
                [
                    _summarize(
                        "region_png_uncached",
                        f"Native viewport crop {reg_w}x{reg_h} ({ch_label})",
                        "uncached",
                        "png",
                        _measure(
                            lambda: self._time_stream_png(self.uncached, self.overrides_3ch, region=viewport),
                            warmup=warmup,
                            runs=runs,
                        ),
                    ),
                    _summarize(
                        "region_png_cached",
                        f"Native viewport crop {reg_w}x{reg_h} ({ch_label})",
                        "cached",
                        "png",
                        _measure(
                            lambda: self._time_stream_png(self.cached, self.overrides_3ch, region=viewport),
                            warmup=warmup,
                            runs=runs,
                        ),
                    ),
                    _summarize(
                        "region_jpeg_cached",
                        f"Native viewport crop {reg_w}x{reg_h} ({ch_label})",
                        "cached",
                        "jpeg",
                        _measure(
                            lambda: self._time_jpeg(self.cached, self.overrides_3ch, region=viewport),
                            warmup=warmup,
                            runs=runs,
                        ),
                    ),
                ]
            )

        return results


def _format_size(num_bytes: int | None) -> str:
    if num_bytes is None:
        return "—"
    if num_bytes >= _MIB:
        return f"{num_bytes / _MIB:.2f} MiB"
    return f"{num_bytes / 1024:.1f} KiB"


def _format_delta(current_ms: float, baseline_ms: float | None) -> str:
    if baseline_ms is None or baseline_ms <= 0:
        return "—"
    ratio = baseline_ms / current_ms if current_ms > 0 else float("inf")
    pct = ((current_ms - baseline_ms) / baseline_ms) * 100.0
    sign = "+" if pct > 0 else ""
    return f"{sign}{pct:.1f}% ({ratio:.2f}x)"


def format_markdown_report(
    env: dict[str, Any],
    fixture: FixtureInfo,
    config: BenchmarkConfig,
    scenarios: Sequence[ScenarioStats],
    baseline_medians: dict[str, float] | None = None,
) -> str:
    """Render benchmark environment, fixture info, and scenario stats as Markdown."""
    pkgs = env["packages"]
    lines = [
        "# OME-TIFF Rendering Benchmark",
        "",
        "## Environment",
        f"- **CPU**: {env['cpu_model']} ({env['cpu_physical_cores']}P / {env['cpu_logical_cores']}L cores)",
        f"- **RAM**: {env['ram_total_gib']} GiB",
        f"- **OS**: {env['platform']} ({env['machine']})",
        f"- **Python**: {env['python']} | **NumPy**: {pkgs['numpy']} | **Pillow**: {pkgs['pillow']} "
        f"| **tifffile**: {pkgs['tifffile']} | **zarr**: {pkgs['zarr']}",
        f"- **Git SHA**: `{env['git_sha'] or 'unknown'}` | **Runs**: {config.runs} (warmup={config.warmup}, "
        f"cache={config.cache_mb} MiB)",
        "",
        "## Fixture",
        f"- **Image**: `{fixture.filename}` ({fixture.source}, {_format_size(fixture.disk_bytes)} on disk)",
        f"- **Dimensions**: `{fixture.width}x{fixture.height}`, C={fixture.size_c}, Z={fixture.size_z}, "
        f"T={fixture.size_t}, dtype=`{fixture.pixel_type}`, tile=`{fixture.tile_size or 'untiled'}`, "
        f"compression=`{fixture.compression}`",
        "",
        "## Results",
        "",
    ]

    header = "| Scenario | Mode | Format | Median (ms) | IQR (ms) | p95 (ms) | TTFB (ms) | Payload |"
    sep = "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |"
    if baseline_medians is not None:
        header += " vs Baseline |"
        sep += " ---: |"
    lines.extend([header, sep])

    for item in scenarios:
        ttfb = f"{item.ttfb_median_ms:.2f}" if item.ttfb_median_ms is not None else "—"
        row = (
            f"| {item.label} | {item.mode} | {item.output_format} | {item.median_ms:.2f} | "
            f"{item.iqr_ms:.2f} | {item.p95_ms:.2f} | {ttfb} | {_format_size(item.payload_bytes)} |"
        )
        if baseline_medians is not None:
            row += f" {_format_delta(item.median_ms, baseline_medians.get(item.name))} |"
        lines.append(row)

    lines.append("")
    return "\n".join(lines)


_ANSI_RESET = "\x1b[0m"
_ANSI_BOLD = "\x1b[1m"
_ANSI_DIM = "\x1b[2m"
_ANSI_RED = "\x1b[31m"
_ANSI_GREEN = "\x1b[32m"
_ANSI_YELLOW = "\x1b[33m"
_ANSI_BLUE = "\x1b[34m"
_ANSI_CYAN = "\x1b[36m"


def _should_use_color(*, force_no_color: bool = False) -> bool:
    """Return True when ANSI colors should be emitted on stdout."""
    if force_no_color or os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("FORCE_COLOR") not in {None, "", "0"}:
        return True
    return sys.stdout.isatty()


def _style(text: str, *codes: str, color: bool) -> str:
    if not color or not codes:
        return text
    return f"{''.join(codes)}{text}{_ANSI_RESET}"


def _scenario_group(name: str) -> str:
    """Map a scenario identifier to its logical group for dividers and speedup baselines."""
    for prefix in ("304_revalidation", "full_plane", "enable_4th_channel", "preview", "region"):
        if name.startswith(prefix):
            return prefix
    return name


def _format_speedup(item: ScenarioStats, group_uncached_ms: float | None) -> tuple[str, tuple[str, ...]]:
    """Return formatted speedup text and ANSI style codes against the group's uncached median."""
    if item.mode == "uncached":
        return "baseline", (_ANSI_DIM,)
    if group_uncached_ms is None or item.median_ms <= 0:
        return "—", (_ANSI_DIM,)
    ratio = group_uncached_ms / item.median_ms
    text = f"{ratio:.1f}x" if ratio >= 10.0 else f"{ratio:.2f}x"
    if ratio >= 2.0:
        return text, (_ANSI_BOLD, _ANSI_GREEN)
    if ratio >= 1.05:
        return text, (_ANSI_GREEN,)
    if ratio < 0.95:
        return text, (_ANSI_RED,)
    return text, (_ANSI_DIM,)


def _render_summary_panel(
    env: dict[str, Any],
    fixture: FixtureInfo,
    config: BenchmarkConfig,
    *,
    color: bool,
) -> list[str]:
    """Render a rounded Unicode metadata box summarizing environment, fixture, and config."""
    pkgs = env["packages"]
    rows: list[tuple[str, str]] = [
        (
            "Hardware",
            f"{env['cpu_model']} ({env['cpu_physical_cores']}P/{env['cpu_logical_cores']}L) · "
            f"{env['ram_total_gib']} GiB RAM · {env['platform']} ({env['machine']})",
        ),
        (
            "Runtime",
            f"Python {env['python']} · NumPy {pkgs['numpy']} · Pillow {pkgs['pillow']} · "
            f"tifffile {pkgs['tifffile']} · zarr {pkgs['zarr']}",
        ),
        (
            "Fixture",
            f"{fixture.filename} ({_format_size(fixture.disk_bytes)}, {fixture.source})",
        ),
        (
            "Image",
            f"{fixture.width}x{fixture.height} · C={fixture.size_c} Z={fixture.size_z} T={fixture.size_t} · "
            f"{fixture.pixel_type} · tile={fixture.tile_size or 'untiled'} · {fixture.compression}",
        ),
        (
            "Config",
            f"runs={config.runs} · warmup={config.warmup} · cache={config.cache_mb} MiB · "
            f"git={env['git_sha'] or 'unknown'}",
        ),
    ]
    title = "OME-TIFF Rendering Benchmark"
    label_w = max(len(label) for label, _ in rows)
    inner_w = max(len(title), *(label_w + 2 + len(val) for _, val in rows))

    def _border(text: str) -> str:
        return _style(text, _ANSI_DIM, color=color)

    lines = [
        _border(f"╭{'─' * (inner_w + 2)}╮"),
        f"{_border('│')} {_style(title.ljust(inner_w), _ANSI_BOLD, _ANSI_CYAN, color=color)} {_border('│')}",
        _border(f"├{'─' * (inner_w + 2)}┤"),
    ]
    for label, value in rows:
        pad = " " * (inner_w - label_w - 2 - len(value))
        styled_label = _style(label.ljust(label_w), _ANSI_BOLD, color=color)
        lines.append(f"{_border('│')} {styled_label}  {value}{pad} {_border('│')}")
    lines.append(_border(f"╰{'─' * (inner_w + 2)}╯"))
    return lines


def _render_cell(text: str, width: int, *, right_align: bool, codes: tuple[str, ...], color: bool) -> str:
    padded = text.rjust(width) if right_align else text.ljust(width)
    return _style(padded, *codes, color=color)


def _format_table_row(
    item: ScenarioStats,
    group_uncached_ms: float | None,
    baseline_medians: dict[str, float] | None,
) -> list[tuple[str, tuple[str, ...]]]:
    """Build raw cell texts and ANSI styles for one scenario row."""
    mode_codes = (_ANSI_GREEN,) if item.mode == "cached" else (_ANSI_YELLOW,)
    fmt_codes = {
        "jpeg": (_ANSI_CYAN,),
        "png": (_ANSI_BLUE,),
    }.get(item.output_format, (_ANSI_DIM,))
    ttfb_text = f"{item.ttfb_median_ms:.2f}" if item.ttfb_median_ms is not None else "—"
    ttfb_codes = () if item.ttfb_median_ms is not None else (_ANSI_DIM,)
    payload_text = _format_size(item.payload_bytes)
    payload_codes = () if item.payload_bytes is not None else (_ANSI_DIM,)
    speedup_text, speedup_codes = _format_speedup(item, group_uncached_ms)

    cells: list[tuple[str, tuple[str, ...]]] = [
        (item.label, ()),
        (item.mode, mode_codes),
        (item.output_format, fmt_codes),
        (f"{item.median_ms:.2f}", (_ANSI_BOLD,)),
        (f"{item.iqr_ms:.2f}", (_ANSI_DIM,)),
        (f"{item.p95_ms:.2f}", (_ANSI_DIM,)),
        (ttfb_text, ttfb_codes),
        (payload_text, payload_codes),
        (speedup_text, speedup_codes),
    ]
    if baseline_medians is not None:
        base_ms = baseline_medians.get(item.name)
        delta_text = _format_delta(item.median_ms, base_ms)
        if base_ms is None or base_ms <= 0:
            delta_codes: tuple[str, ...] = (_ANSI_DIM,)
        elif item.median_ms <= base_ms * 0.95:
            delta_codes = (_ANSI_BOLD, _ANSI_GREEN)
        elif item.median_ms >= base_ms * 1.05:
            delta_codes = (_ANSI_BOLD, _ANSI_RED)
        else:
            delta_codes = (_ANSI_DIM,)
        cells.append((delta_text, delta_codes))
    return cells


def format_console_report(
    env: dict[str, Any],
    fixture: FixtureInfo,
    config: BenchmarkConfig,
    scenarios: Sequence[ScenarioStats],
    baseline_medians: dict[str, float] | None = None,
    *,
    color: bool = True,
) -> str:
    """Render benchmark results as an aligned Unicode console table with optional ANSI color."""
    columns: list[tuple[str, bool]] = [
        ("Scenario", False),
        ("Mode", False),
        ("Fmt", False),
        ("Median ms", True),
        ("IQR", True),
        ("p95", True),
        ("TTFB ms", True),
        ("Payload", True),
        ("Speedup", True),
    ]
    if baseline_medians is not None:
        columns.append(("vs Baseline", True))

    group_baselines: dict[str, float] = {}
    for item in scenarios:
        group = _scenario_group(item.name)
        if item.mode == "uncached" and group not in group_baselines:
            group_baselines[group] = item.median_ms

    rows = [
        (
            _scenario_group(item.name),
            _format_table_row(item, group_baselines.get(_scenario_group(item.name)), baseline_medians),
        )
        for item in scenarios
    ]

    widths = [
        max(len(col_title), *(len(row_cells[idx][0]) for _, row_cells in rows))
        for idx, (col_title, _) in enumerate(columns)
    ]

    def _rule(left: str, mid: str, right: str, *, fill: str = "─") -> str:
        body = mid.join(fill * (w + 2) for w in widths)
        return _style(f"{left}{body}{right}", _ANSI_DIM, color=color)

    sep = _style("│", _ANSI_DIM, color=color)
    header_cells = [
        _render_cell(title, widths[idx], right_align=right_align, codes=(_ANSI_BOLD, _ANSI_CYAN), color=color)
        for idx, (title, right_align) in enumerate(columns)
    ]

    lines = [
        *_render_summary_panel(env, fixture, config, color=color),
        "",
        _rule("┌", "┬", "┐"),
        f"{sep} {f' {sep} '.join(header_cells)} {sep}",
        _rule("╞", "╪", "╡", fill="═"),
    ]

    prev_group: str | None = None
    for group, row_cells in rows:
        if prev_group is not None and group != prev_group:
            lines.append(_rule("├", "┼", "┤"))
        prev_group = group
        rendered = [
            _render_cell(text, widths[idx], right_align=columns[idx][1], codes=codes, color=color)
            for idx, (text, codes) in enumerate(row_cells)
        ]
        lines.append(f"{sep} {f' {sep} '.join(rendered)} {sep}")

    lines.append(_rule("└", "┴", "┘"))
    lines.append("")
    return "\n".join(lines)


def _load_baseline(path: Path) -> dict[str, float]:
    """Load scenario median timings from a previously saved JSON benchmark report."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {entry["name"]: float(entry["median_ms"]) for entry in payload.get("scenarios", [])}


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reproducible OME-TIFF display rendering benchmark (uncached vs cached, PNG vs JPEG, regions)."
    )
    parser.add_argument("--size", type=int, default=4096, help="Synthetic image width/height in pixels (default: 4096)")
    parser.add_argument("--channels", type=int, default=4, help="Synthetic channel count (default: 4)")
    parser.add_argument("--z-planes", type=int, default=4, help="Synthetic Z-plane count (default: 4)")
    parser.add_argument(
        "--tile-size",
        type=int,
        default=256,
        help="TIFF tile size in pixels; pass 0 for untiled single-strip (default: 256)",
    )
    parser.add_argument(
        "--compression",
        choices=("zlib", "lzw", "none"),
        default="zlib",
        help="TIFF compression for synthetic fixture (default: zlib)",
    )
    parser.add_argument(
        "--dtype",
        choices=("uint16", "uint8"),
        default="uint16",
        help="Pixel dtype for synthetic fixture (default: uint16)",
    )
    parser.add_argument("--preview-size", type=int, default=1024, help="max_size preview target (default: 1024)")
    parser.add_argument("--region-size", type=int, default=1024, help="Native viewport crop side (default: 1024)")
    parser.add_argument("--cache-mb", type=int, default=256, help="OmeRenderCache pixel budget in MiB (default: 256)")
    parser.add_argument("--warmup", type=int, default=1, help="Warmup iterations per scenario (default: 1)")
    parser.add_argument("--runs", type=int, default=5, help="Measured iterations per scenario (default: 5)")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for synthetic fixture (default: 42)")
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Optional path to an existing OME-TIFF file to benchmark instead of generating a synthetic fixture",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Write full structured JSON benchmark results (with raw samples and provenance) to this path",
    )
    parser.add_argument(
        "--compare",
        type=Path,
        default=None,
        help="Compare current medians against a baseline JSON report produced by --output-json",
    )
    parser.add_argument(
        "--format",
        choices=("pretty", "markdown"),
        default="pretty",
        help="Console output format: aligned Unicode table ('pretty') or 'markdown' (default: pretty)",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color codes in pretty console output (also honors NO_COLOR env var)",
    )
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "--":
        raw_args = raw_args[1:]
    return parser.parse_args(raw_args)


def _open_fixture(path: Path, config: BenchmarkConfig, *, synthetic: bool) -> tuple[OmeImageInfo, FixtureInfo]:
    """Inspect the fixture via ``OmeTiffReader`` and build its ``FixtureInfo``."""
    storage = MediaStorage(root=path)
    with OmeTiffReader().open(storage) as handle:
        info = handle.info
        chunk_h = handle.chunk_height(0)
    fixture = FixtureInfo(
        source="synthetic" if synthetic else "file",
        filename=path.name,
        disk_bytes=path.stat().st_size,
        width=info.size_x,
        height=info.size_y,
        size_c=info.size_c,
        size_z=info.size_z,
        size_t=info.size_t,
        pixel_type=info.pixel_type,
        tile_size=chunk_h,
        compression=config.compression if synthetic else "input",
    )
    return info, fixture


def run_benchmark(config: BenchmarkConfig) -> tuple[dict[str, Any], FixtureInfo, list[ScenarioStats]]:
    """Run the full OME rendering benchmark suite and return environment, fixture, and stats."""
    env = collect_environment()
    if config.input_path is not None:
        fixture_path = config.input_path.expanduser().resolve()
        info, fixture = _open_fixture(fixture_path, config, synthetic=False)
        runner = _BenchmarkRunner(info, MediaStorage(root=fixture_path), config)
        try:
            return env, fixture, runner.run_all()
        finally:
            runner.close()

    with tempfile.TemporaryDirectory(prefix="geti_ome_bench_") as tmp_dir:
        fixture_path = create_synthetic_fixture(Path(tmp_dir), config)
        info, fixture = _open_fixture(fixture_path, config, synthetic=True)
        runner = _BenchmarkRunner(info, MediaStorage(root=fixture_path), config)
        try:
            return env, fixture, runner.run_all()
        finally:
            runner.close()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for the OME-TIFF rendering benchmark."""
    logger.disable("app")
    args = _parse_args(argv)
    config = BenchmarkConfig(
        size=args.size,
        channels=args.channels,
        z_planes=args.z_planes,
        tile_size=args.tile_size,
        compression=args.compression,
        dtype=args.dtype,
        preview_size=args.preview_size,
        region_size=args.region_size,
        cache_mb=args.cache_mb,
        warmup=args.warmup,
        runs=args.runs,
        seed=args.seed,
        input_path=args.input,
    )
    baseline = _load_baseline(args.compare) if args.compare is not None else None
    env, fixture, scenarios = run_benchmark(config)
    if args.format == "markdown":
        report = format_markdown_report(env, fixture, config, scenarios, baseline_medians=baseline)
    else:
        report = format_console_report(
            env,
            fixture,
            config,
            scenarios,
            baseline_medians=baseline,
            color=_should_use_color(force_no_color=args.no_color),
        )
    sys.stdout.write(report)

    if args.output_json is not None:
        payload = {
            "environment": env,
            "config": {
                **dataclasses.asdict(config),
                "input_path": str(config.input_path) if config.input_path is not None else None,
            },
            "fixture": dataclasses.asdict(fixture),
            "scenarios": [dataclasses.asdict(item) for item in scenarios],
        }
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
