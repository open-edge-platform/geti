# Copyright (C) 2024 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
"""Test of Module for getitune custom metrices."""

from __future__ import annotations

import pytest
import torch

from getitune.metrics.fmeasure import FMeasure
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

    def test_confidence_sweep_with_ties_and_empty_images(self) -> None:
        """Equal scores drop together, including predictions in images without targets."""
        metric = FMeasure(label_info=LabelInfo.from_num_classes(2))
        box = torch.tensor([[0.0, 0.0, 1.0, 1.0]])
        preds = [
            {
                "boxes": torch.cat([box + 2, box, box + 4]),
                "labels": torch.tensor([0, 0, 1]),
                "scores": torch.tensor([0.25, 0.5, 0.5]),
            },
            {"boxes": box, "labels": torch.tensor([0]), "scores": torch.tensor([0.25])},
            {"boxes": box[:0], "labels": torch.empty(0, dtype=torch.long), "scores": torch.empty(0)},
        ]
        targets = [
            {"boxes": torch.cat([box, box + 4]), "labels": torch.tensor([0, 1])},
            {"boxes": box[:0], "labels": torch.empty(0, dtype=torch.long)},
            {"boxes": box, "labels": torch.tensor([1])},
        ]
        metric.update(preds, targets)
        metric.compute()

        curve = metric.f_measure_per_confidence
        assert curve is not None
        # Two true positives, three targets and either four, two, or zero predictions.
        expected = [4 / 7 if t < 0.25 else 4 / 5 if t < 0.5 else 0.0 for t in curve["xs"]]
        assert curve["ys"] == pytest.approx(expected)
        assert metric.best_confidence_threshold == pytest.approx(0.475)
        assert metric.f_measure_per_label == pytest.approx({"label_0": 1.0, "label_1": 2 / 3})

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
