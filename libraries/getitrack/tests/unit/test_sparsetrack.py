# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Behavioral tests for SparseTrack's near-to-far cascade."""

import numpy as np
import pytest

from getitrack.algorithms import SparseTrackTracker
from getitrack.algorithms.configs.sparsetrack import SparseTrackConfig
from getitrack.core.detection import Detections


def _frame(frame_id, boxes, scores, classes=None) -> Detections:
    return Detections(
        bboxes=np.asarray(boxes, dtype=np.float32).reshape(-1, 4),
        scores=np.asarray(scores, dtype=np.float32),
        class_ids=np.asarray(classes if classes is not None else [0] * len(scores), dtype=np.int64),
        frame_id=frame_id,
    )


@pytest.mark.parametrize(
    ("score", "high_levels", "low_levels", "expected"),
    [(0.3, 3, 1, [0, 1]), (0.3, 1, 3, [1, 0]), (0.95, 1, 3, [0, 1]), (0.95, 3, 1, [1, 0])],
)
def test_near_track_gets_first_choice_in_each_score_pass(score, high_levels, low_levels, expected):
    tracker = SparseTrackTracker(SparseTrackConfig(depth_levels=high_levels, depth_levels_low=low_levels))
    tracker.update(_frame(0, [[0, 0, 100, 100], [8, 0, 108, 98]], [0.95, 0.95]))
    # Global IoU favors horizontal alignment. The cascade prioritizes the lower bottom edge.
    out = tracker.update(_frame(1, [[0, 0, 100, 98], [8, 0, 108, 100]], [score, score]))
    assert out.track_ids.tolist() == [1, 2]
    assert out.det_indices is not None
    assert out.det_indices.tolist() == expected


def test_unmatched_candidates_cross_empty_levels_and_keep_source_indices():
    tracker = SparseTrackTracker(SparseTrackConfig(depth_levels=8, class_filter=[0, 1]))
    tracker.update(_frame(0, [[0, 0, 10, 51], [30, 0, 40, 50]], [0.95, 0.95], [0, 1]))
    # Near track and near detection cannot match. Both must survive until the far level.
    out = tracker.update(_frame(1, [[8, 0, 18, 80], [30, 0, 40, 51], [0, 0, 10, 50]], [0.95] * 3, [2, 1, 0]))
    assert out.track_ids.tolist() == [1, 2]
    assert out.det_indices is not None
    assert out.det_indices.tolist() == [2, 1]


def test_equal_depths_empty_frame_and_reactivation():
    tracker = SparseTrackTracker(SparseTrackConfig(depth_levels=4))
    boxes = [[0, 0, 10, 20], [30, 0, 40, 20]]
    tracker.update(_frame(0, boxes, [0.9, 0.9]))
    assert len(tracker.update(_frame(1, [], []))) == 0
    assert len(tracker.update(_frame(2, boxes, [0.3, 0.3]))) == 0
    out = tracker.update(_frame(3, boxes[::-1], [0.9, 0.9]))
    assert out.track_ids.tolist() == [1, 2]
    assert out.det_indices is not None
    assert out.det_indices.tolist() == [1, 0]
    tracker.reset()
    assert tracker.tracks == []
    assert tracker.update(_frame(0, boxes[:1], [0.9])).track_ids.tolist() == [1]
