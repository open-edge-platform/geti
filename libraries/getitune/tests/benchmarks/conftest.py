# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared fixtures for preprocessing throughput benchmarks.

CLI options ``--data-root`` and ``--output-root`` are defined in the root
``tests/conftest.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register benchmark-specific CLI options."""
    parser.addoption(
        "--dataset",
        action="store",
        default=None,
        help="Dataset directory path or subdirectory name under --data-root for real-dataset benchmarks.",
    )
    parser.addoption(
        "--max-batches",
        action="store",
        type=int,
        default=50,
        help="Maximum measured batches for real-dataset benchmarks (0 = full epoch). Defaults to 50.",
    )


@pytest.fixture(scope="session")
def benchmark_max_batches(pytestconfig: pytest.Config) -> int | None:
    """Return the batch cap for real-dataset benchmarks, or ``None`` for a full epoch."""
    value: int = pytestconfig.getoption("--max-batches")
    return None if value <= 0 else value


@pytest.fixture(scope="session")
def benchmark_dataset(pytestconfig: pytest.Config) -> Path:
    """Resolve the dataset path for real-dataset benchmarks from ``--dataset`` / ``--data-root``.

    Supports either:
    - ``--data-root /path/to/datasets --dataset wgisd``
    - ``--data-root /path/to/datasets/wgisd``
    - ``--dataset /path/to/datasets/wgisd``

    Skips real-dataset benchmarks when neither flag points to a dataset.
    """
    data_root = Path(pytestconfig.getoption("--data-root"))
    dataset_opt: str | None = pytestconfig.getoption("--dataset")

    if dataset_opt is not None:
        direct = Path(dataset_opt)
        if direct.exists():
            return direct
        under_root = data_root / dataset_opt
        if under_root.exists():
            return under_root
        msg = f"Benchmark dataset {dataset_opt!r} not found as path or under --data-root ({data_root})"
        raise FileNotFoundError(msg)

    if data_root != Path("data") and data_root.exists():
        return data_root

    pytest.skip("Real-dataset benchmark skipped (pass --data-root /path/to/dataset or --dataset <name>)")


@pytest.fixture(scope="session")
def benchmark_report_dir(pytestconfig: pytest.Config) -> Path:
    """Directory that collects benchmark JSON artifacts."""
    root = pytestconfig.getoption("--output-root") or ".benchmarks"
    path = Path(root) / "preprocessing"
    path.mkdir(parents=True, exist_ok=True)
    return path
