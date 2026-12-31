# Copyright (C) 2024 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
"""Test of Module for getitune custom metrices."""

from __future__ import annotations

import numpy as np
import pytest
import torch

from getitune.metrics.fmeasure import FMeasure, _ResultCounters, get_iou_matrix, get_n_false_negatives
from getitune.types.label import LabelInfo


class TestFMeasure:
    @pytest.fixture
    def fxt_preds(self) -> list[dict[str, torch.Tensor]]:
        return [
            {
                "boxes": torch.Tensor([[0.7, 0.6, 0.9, 0.6], [0.2, 0.5, 0.8, 0.6]]),
                "labels": torch.IntTensor([0, 0]),
                "scores": torch.Tensor([0.9, 0.8]),
            },
            {
                "boxes": torch.Tensor([[0.3, 0.4, 0.6, 0.6], [0.3, 0.3, 0.4, 0.5]]),
                "labels": torch.IntTensor([0, 0]),
                "scores": torch.Tensor([0.9, 0.8]),
            },
        ]

    @pytest.fixture
    def fxt_targets(self) -> list[dict[str, torch.Tensor]]:
        return [
            {
                "boxes": torch.Tensor([[0.8, 0.6, 0.9, 0.7], [0.3, 0.5, 0.8, 0.7]]),
                "labels": torch.IntTensor([0, 0]),
            },
            {
                "boxes": torch.Tensor([[0.4, 0.4, 0.6, 0.6], [0.3, 0.3, 0.4, 0.4]]),
                "labels": torch.IntTensor([0, 0]),
            },
        ]

    def test_fmeasure(self, fxt_preds, fxt_targets) -> None:
        """Check whether f1 score is same with getitune 1.x version."""
        metric = FMeasure(label_info=LabelInfo.from_num_classes(1))
        metric.update(fxt_preds, fxt_targets)
        assert isinstance(metric.preds[0], torch.Tensor)
        assert isinstance(metric.targets[0], torch.Tensor)
        assert metric.preds[0].device == fxt_preds[0]["boxes"].device
        result = metric.compute()
        assert result["f1-score"] == 0.5
        best_confidence_threshold = metric.best_confidence_threshold
        assert isinstance(best_confidence_threshold, float)

        metric.reset()
        assert metric.preds == []
        assert metric.targets == []

        low_f1_preds = [
            {
                "boxes": torch.Tensor([[0.0, 0.0, 0.1, 0.1]]),
                "labels": torch.IntTensor([0]),
                "scores": torch.Tensor([0.9]),
            },
        ]
        low_f1_targets = [
            {"boxes": torch.Tensor([[0.8, 0.8, 0.9, 0.9]]), "labels": torch.IntTensor([0])},
        ]
        metric.update(low_f1_preds, low_f1_targets)
        result = metric.compute()
        assert result["f1-score"] < 0.5
        assert metric.current_confidence_threshold != best_confidence_threshold
        assert metric.best_confidence_threshold == best_confidence_threshold

    def test_fmeasure_with_fixed_threshold(self, fxt_preds, fxt_targets) -> None:
        """Check fmeasure can compute f1 score given confidence threshold."""
        metric = FMeasure(label_info=LabelInfo.from_num_classes(1))

        metric.update(fxt_preds, fxt_targets)
        result = metric.compute(best_confidence_threshold=0.85)
        assert result["f1-score"] == 0.3333333432674408

    @pytest.mark.parametrize(
        ("iou_matrix", "expected_fn", "expected_precision", "expected_recall", "expected_f1"),
        [
            pytest.param(
                get_iou_matrix(
                    [(0, 0, 10, 10, "a", 0.0), (1, 0, 11, 10, "a", 0.0)],
                    [(0, 0, 10, 10, "a", 0.9), (1, 0, 11, 10, "a", 0.8)],
                ),
                0,
                1.0,
                1.0,
                1.0,
                id="overlapping-2-for-2",
            ),
            pytest.param(
                get_iou_matrix(
                    [(0, 0, 10, 10, "a", 0.0), (1, 0, 11, 10, "a", 0.0)],
                    [(0, 0, 10, 10, "a", 0.95), (1, 0, 11, 10, "a", 0.90), (0.5, 0, 10.5, 10, "a", 0.85)],
                ),
                0,
                2.0 / 3.0,
                1.0,
                0.8,
                id="overlapping-2-gt-3-preds",
            ),
            pytest.param(
                get_iou_matrix(
                    [(0, 0, 10, 10, "a", 0.0), (0, 0, 10, 10, "a", 0.0)],
                    [(0, 0, 5, 10, "a", 0.9)],
                ),
                1,
                1.0,
                0.5,
                2.0 / 3.0,
                id="exact-boundary-iou",
            ),
            pytest.param(np.array([[0.9, 0.7], [0.6, 0.0]]), 0, 1.0, 1.0, 1.0, id="max-matching-beats-greedy"),
        ],
    )
    def test_get_n_false_negatives_overlapping_and_boundary(
        self,
        iou_matrix: np.ndarray,
        expected_fn: int,
        expected_precision: float,
        expected_recall: float,
        expected_f1: float,
    ) -> None:
        """Maximum 1-to-1 matching avoids F1=0, negative F1, precision > 1.0, and greedy under-matching."""
        n_gt, n_pred = iou_matrix.shape
        fn = get_n_false_negatives(iou_matrix, 0.5)
        metrics = _ResultCounters(fn, n_gt, n_pred).calculate_f_measure()
        assert fn == expected_fn
        assert metrics.precision == pytest.approx(expected_precision)
        assert metrics.recall == pytest.approx(expected_recall)
        assert metrics.f_measure == pytest.approx(expected_f1)

    @pytest.mark.parametrize(
        ("shape", "expected_fn"),
        [
            pytest.param((0, 3), 0, id="no-gt"),
            pytest.param((3, 0), 3, id="no-preds"),
            pytest.param((0, 0), 0, id="both-empty"),
        ],
    )
    def test_get_n_false_negatives_empty_matrices(self, shape: tuple[int, int], expected_fn: int) -> None:
        """Empty IoU matrices return the number of ground-truth boxes."""
        assert get_n_false_negatives(np.empty(shape), 0.5) == expected_fn
