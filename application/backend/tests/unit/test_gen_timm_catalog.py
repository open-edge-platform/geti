# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import sys
from importlib import resources
from pathlib import Path
from unittest.mock import patch

import pytest

from app import gen_timm_catalog


@pytest.fixture
def runtime_catalog_path() -> Path:
    resource = resources.files("app.supported_models").joinpath("timm_catalog_snapshot.json")
    return Path(str(resource)).resolve()


def test_default_output_matches_runtime_catalog_location(runtime_catalog_path: Path) -> None:
    assert gen_timm_catalog._DEFAULT_OUTPUT.resolve() == runtime_catalog_path


def test_parse_args_uses_runtime_catalog_location_by_default(
    monkeypatch: pytest.MonkeyPatch, runtime_catalog_path: Path
) -> None:
    monkeypatch.setattr(sys, "argv", ["gen_timm_catalog.py"])

    args = gen_timm_catalog._parse_args()

    assert args.output.resolve() == runtime_catalog_path


def test_parse_args_accepts_explicit_output_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    custom_output = tmp_path / "custom_dir" / "timm_catalog_snapshot.json"
    monkeypatch.setattr(sys, "argv", ["gen_timm_catalog.py", "--output", str(custom_output)])

    args = gen_timm_catalog._parse_args()

    assert args.output == custom_output


def test_main_writes_snapshot_to_explicit_output_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    custom_output = tmp_path / "nested" / "timm_catalog_snapshot.json"
    fake_snapshot = {"timm_version": "0.0.0-test", "backbones": []}
    monkeypatch.setattr(sys, "argv", ["gen_timm_catalog.py", "--output", str(custom_output)])

    with patch.object(gen_timm_catalog, "generate_snapshot", return_value=fake_snapshot) as mock_generate:
        gen_timm_catalog.main()

    mock_generate.assert_called_once_with(
        output=custom_output,
        imagenet_results_csv=None,
        model_licenses_csv=None,
        limit=None,
    )
    assert json.loads(custom_output.read_text(encoding="utf-8")) == fake_snapshot
