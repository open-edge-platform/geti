# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Shared fixtures for preprocessing throughput benchmarks.

CLI options ``--data-root`` and ``--output-root`` are defined in the root
``tests/conftest.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def benchmark_report_dir(pytestconfig: pytest.Config) -> Path:
    """Directory that collects benchmark JSON artifacts."""
    root = pytestconfig.getoption("--output-root") or ".benchmarks"
    path = Path(root) / "preprocessing"
    path.mkdir(parents=True, exist_ok=True)
    return path
