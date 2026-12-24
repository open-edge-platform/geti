# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Configuration for the SparseTrack depth-cascading tracker."""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import Field

from getitrack.algorithms.configs.bytetrack import ByteTrackConfig
from getitrack.config import AlgorithmType


class SparseTrackConfig(ByteTrackConfig):
    """SparseTrack parameters with the MOT17 high- and low-score depth settings."""

    _NEW_TRACK_MARGIN: ClassVar[float] = 0.05

    algorithm: Literal[AlgorithmType.SPARSETRACK] = AlgorithmType.SPARSETRACK  # pyrefly: ignore[bad-override]
    """Algorithm identifier for SparseTrack."""

    match_threshold: Annotated[float, Field(ge=0.0, le=2.5)] = 0.75
    """Maximum score-fused cost in the high-score pass."""

    high_score_threshold: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6
    """Confidence threshold separating the two association passes."""

    depth_levels: Annotated[int, Field(ge=1)] = 1
    """Number of depth intervals in the high-score pass."""

    depth_levels_low: Annotated[int, Field(ge=1)] = 3
    """Number of depth intervals in the low-score pass."""
