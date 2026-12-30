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

    def test_get_n_false_negatives_overlapping_and_boundary(self) -> None:
        """1-to-1 matching avoids F1=0, negative F1, and precision > 1.0 on overlapping boxes."""
        # Case 1: Perfect 2-for-2 overlapping match -> TP=2, P=1.0, R=1.0, F1=1.0
        gt1 = [(0, 0, 10, 10, "a", 0.0), (1, 0, 11, 10, "a", 0.0)]
        pr1 = [(0, 0, 10, 10, "a", 0.9), (1, 0, 11, 10, "a", 0.8)]
        fn1 = get_n_false_negatives(get_iou_matrix(gt1, pr1), 0.5)
        m1 = _ResultCounters(fn1, len(gt1), len(pr1)).calculate_f_measure()
        assert fn1 == 0
        assert m1.precision == pytest.approx(1.0)
        assert m1.recall == pytest.approx(1.0)
        assert m1.f_measure == pytest.approx(1.0)

        # Case 2: 2 overlapping GT, 3 overlapping preds -> TP=2, P=2/3, R=1.0, F1=0.8
        gt2 = [(0, 0, 10, 10, "a", 0.0), (1, 0, 11, 10, "a", 0.0)]
        pr2 = [(0, 0, 10, 10, "a", 0.95), (1, 0, 11, 10, "a", 0.90), (0.5, 0, 10.5, 10, "a", 0.85)]
        fn2 = get_n_false_negatives(get_iou_matrix(gt2, pr2), 0.5)
        m2 = _ResultCounters(fn2, len(gt2), len(pr2)).calculate_f_measure()
        assert fn2 == 0
        assert m2.precision == pytest.approx(2.0 / 3.0)
        assert m2.recall == pytest.approx(1.0)
        assert m2.f_measure == pytest.approx(0.8)

        # Case 3: Exact boundary IoU == 0.5, 2 GT and 1 pred -> TP=1, P=1.0, R=0.5, F1=2/3
        gt3 = [(0, 0, 10, 10, "a", 0.0), (0, 0, 10, 10, "a", 0.0)]
        pr3 = [(0, 0, 5, 10, "a", 0.9)]
        fn3 = get_n_false_negatives(get_iou_matrix(gt3, pr3), 0.5)
        m3 = _ResultCounters(fn3, len(gt3), len(pr3)).calculate_f_measure()
        assert fn3 == 1
        assert m3.precision == pytest.approx(1.0)
        assert m3.recall == pytest.approx(0.5)
        assert m3.f_measure == pytest.approx(2.0 / 3.0)

        # Case 4: Empty matrices
        assert get_n_false_negatives(np.empty((0, 3)), 0.5) == 0
        assert get_n_false_negatives(np.empty((3, 0)), 0.5) == 3
        assert get_n_false_negatives(np.empty((0, 0)), 0.5) == 0

        # Case 5: Competing lower-IoU pairs sharing already-matched boxes are skipped
        competing = np.array([[0.9, 0.7], [0.6, 0.0]])
        assert get_n_false_negatives(competing, 0.5) == 1
