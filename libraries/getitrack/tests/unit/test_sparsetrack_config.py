# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""SparseTrack configuration and factory integration."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from getitrack.algorithms import SparseTrackTracker
from getitrack.algorithms.configs.sparsetrack import SparseTrackConfig
from getitrack.config import AlgorithmType, TrackerConfig
from getitrack.core.base import BaseTracker


@pytest.mark.parametrize(
    "config", [SparseTrackConfig(), {"algorithm": "sparsetrack"}, TrackerConfig(algorithm=AlgorithmType.SPARSETRACK)]
)
def test_factory(config):
    assert isinstance(BaseTracker.from_config(config), SparseTrackTracker)


def test_recipe_and_yaml_roundtrip(tmp_path):
    recipe = Path(__file__).parents[2] / "configs" / "sparsetrack.yaml"
    tracker = BaseTracker.from_config(recipe)
    assert isinstance(tracker, SparseTrackTracker)
    assert tracker.config == SparseTrackConfig()
    config = SparseTrackConfig(depth_levels=2, depth_levels_low=8)
    path = tmp_path / "tracker.yaml"
    config.to_yaml(path)
    assert TrackerConfig.from_yaml(path) == config


@pytest.mark.parametrize("values", [{"depth_levels": 0}, {"depth_levels_low": -1}, {"score_threshold": 0.7}])
def test_invalid_config(values):
    with pytest.raises(ValidationError):
        SparseTrackConfig(**values)
