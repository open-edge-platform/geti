# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""SparseTrack depth-cascading matching (Liu et al., arXiv:2306.05238)."""

from __future__ import annotations

from typing import ClassVar, cast

import numpy as np

from getitrack.algorithms.bytetrack import ByteTrackTracker, _subset
from getitrack.algorithms.configs.sparsetrack import SparseTrackConfig
from getitrack.core.detection import Detections
from getitrack.core.registry import register_algorithm


def _depth_levels(bottoms: np.ndarray, count: int) -> np.ndarray:
    """Bin box bottoms from near to far. The image-height offset cancels."""
    depths = float(bottoms.max()) - bottoms.astype(np.float64)
    span = depths.max()
    if span == 0:
        return np.zeros(len(bottoms), dtype=np.int64)
    return np.minimum((depths / span * count).astype(np.int64), count - 1)


@register_algorithm("sparsetrack", config=SparseTrackConfig)
class SparseTrackTracker(ByteTrackTracker):
    """Associate nearby objects first, carrying unmatched candidates into farther depth levels."""

    algorithm_name: ClassVar[str] = "sparsetrack"
    _SECOND_STAGE_COST_LIMIT: ClassVar[float] = 0.3
    _TENTATIVE_COST_LIMIT: ClassVar[float] = 0.8

    def __init__(self, config: SparseTrackConfig) -> None:
        super().__init__(config)

    def _associate_confirmed(
        self,
        track_ids: list[int],
        dets: Detections,
        cost_limit: float,
        *,
        apply_fuse_score: bool,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        config = cast("SparseTrackConfig", self.config)
        levels = config.depth_levels if apply_fuse_score else config.depth_levels_low
        if levels == 1 or not track_ids or not len(dets):
            return self._associate(track_ids, dets, cost_limit, apply_fuse_score=apply_fuse_score)

        track_levels = _depth_levels(np.array([self._tracks[tid].bbox[3] for tid in track_ids]), levels)
        det_levels = _depth_levels(dets.bboxes[:, 3], levels)
        unmatched_tracks = np.empty(0, dtype=np.int64)
        unmatched_dets = np.empty(0, dtype=np.int64)
        matches = []
        for level in np.union1d(track_levels, det_levels):
            rows = np.concatenate((np.flatnonzero(track_levels == level), unmatched_tracks))
            cols = np.concatenate((np.flatnonzero(det_levels == level), unmatched_dets))
            pairs, missed, unused = self._associate(
                [track_ids[i] for i in rows], _subset(dets, cols), cost_limit, apply_fuse_score=apply_fuse_score
            )
            matches.append(np.column_stack((rows[pairs[:, 0]], cols[pairs[:, 1]])))
            unmatched_tracks = rows[missed]
            unmatched_dets = cols[unused]
        return np.concatenate(matches), unmatched_tracks, unmatched_dets
