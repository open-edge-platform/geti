# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import numpy as np
import pytest

from model_api.models.utils import calculate_nms, multiclass_nms, nms


def test_nms_basic():
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [1, 1, 11, 11],
            [50, 50, 60, 60],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8, 0.7])
    keep = nms(boxes, scores, iou_threshold=0.5)
    assert 0 in keep
    assert 2 in keep


def test_nms_no_overlap():
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [20, 20, 30, 30],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8])
    keep = nms(boxes, scores, iou_threshold=0.5)
    assert len(keep) == 2


def test_nms_full_overlap():
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [0, 0, 10, 10],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8])
    keep = nms(boxes, scores, iou_threshold=0.5)
    assert len(keep) == 1


def test_nms_with_max_predictions():
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [20, 20, 30, 30],
            [40, 40, 50, 50],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8, 0.7])
    keep = nms(boxes, scores, iou_threshold=0.5, max_predictions=2)
    assert len(keep) <= 2


@pytest.mark.parametrize("agnostic", [True, False])
@pytest.mark.parametrize(("limit", "expected"), [(2, [0, 2]), (0, [0, 2, 3])])
def test_prediction_limit_counts_kept_boxes(agnostic, limit, expected):
    # The top two candidates describe the same object.
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [1, 1, 11, 11],
            [20, 20, 30, 30],
            [40, 40, 50, 50],
        ],
        dtype=np.float32,
    )
    keep = calculate_nms(
        boxes,
        scores=np.array([0.9, 0.8, 0.7, 0.6]),
        labels=np.array([0, 0, 1, 2]),
        iou_threshold=0.5,
        max_predictions=limit,
        agnostic_nms=agnostic,
        execute_nms=True,
    )
    assert keep == expected


def test_nms_include_boundaries():
    boxes = np.array([[0, 0, 10, 10]], dtype=np.float32)
    scores = np.array([0.9])
    keep = nms(boxes, scores, iou_threshold=0.5, include_boundaries=True)
    assert len(keep) == 1


def test_multiclass_nms_basic():
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [1, 1, 11, 11],
            [50, 50, 60, 60],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8, 0.7])
    labels = np.array([0, 0, 1])
    keep = multiclass_nms(boxes, scores, labels, iou_threshold=0.5)
    assert 0 in keep
    assert 2 in keep


def test_multiclass_nms_preserves_boxes_crossing_image_origin():
    # Shifting class 1 by just max_coordinate + 1 would move its box over class 0.
    boxes = np.array([[0, 0, 10, 10], [-11, -11, 1, 1], [0, 0, 10, 10]], dtype=np.float32)
    scores = np.array([0.9, 0.8, 0.7])
    labels = np.array([0, 1, 0])
    assert multiclass_nms(boxes, scores, labels) == [0, 1]


def test_multiclass_nms_preserves_disjoint_fp16_boxes():
    # The class offset for a 1024-pixel image exceeds the FP16 range.
    boxes = np.array([[0, 0, 24, 24], [1000, 1000, 1024, 1024]], dtype=np.float16)
    scores = np.array([0.9, 0.8])
    labels = np.array([79, 79])
    with np.errstate(over="raise", invalid="raise"):
        assert multiclass_nms(boxes, scores, labels) == [0, 1]


def test_multiclass_nms_empty():
    boxes = np.array([], dtype=np.float32).reshape(0, 4)
    scores = np.array([], dtype=np.float32)
    labels = np.array([], dtype=np.int32)
    keep = multiclass_nms(boxes, scores, labels)
    assert keep == []


def test_calculate_nms_no_execute():
    boxes = np.array([[0, 0, 10, 10]], dtype=np.float32)
    scores = np.array([0.9])
    labels = np.array([0])
    keep = calculate_nms(boxes, scores, labels, execute_nms=False)
    assert keep == [0]


def test_agnostic_nms_suppresses_overlapping_large_fp16_boxes():
    # The first two boxes have IoU above 0.5, but each area exceeds the FP16 range.
    boxes = np.array([[0, 0, 300, 300], [50, 50, 350, 350], [400, 400, 700, 700]], dtype=np.float16)
    scores = np.array([0.9, 0.8, 0.7])
    labels = np.array([0, 1, 1])

    with np.errstate(over="raise", invalid="raise"):
        keep = calculate_nms(boxes, scores, labels, execute_nms=True, agnostic_nms=True, iou_threshold=0.5)

    assert keep == [0, 2]


def test_calculate_nms_agnostic():
    boxes = np.array(
        [
            [0, 0, 10, 10],
            [1, 1, 11, 11],
        ],
        dtype=np.float32,
    )
    scores = np.array([0.9, 0.8])
    labels = np.array([0, 1])
    keep = calculate_nms(boxes, scores, labels, execute_nms=True, agnostic_nms=True, iou_threshold=0.5)
    assert len(keep) >= 1
