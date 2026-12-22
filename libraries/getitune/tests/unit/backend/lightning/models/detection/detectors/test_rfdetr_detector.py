# Copyright (C) 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Test of RFDETRDetector."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import torch
from torch import nn

from getitune.backend.lightning.models.detection.detectors.rfdetr import (
    RFDETRDetector,
    _compute_multi_scale_sizes,
)


class DummyLWDETR(nn.Module):
    """Dummy LWDETR model for testing."""

    def __init__(self, num_classes: int = 10) -> None:
        super().__init__()
        self.num_classes = num_classes
        self._export_mode = False
        self.seen_shapes: list[tuple[int, int]] = []
        # Dummy encoder with backbone for explain mode testing
        self.encoder = DummyEncoder()

    def forward(self, x, targets=None):
        """Forward pass returning pred_boxes, pred_logits, pred_masks."""
        if hasattr(x, "tensors"):
            self.seen_shapes.append((int(x.tensors.shape[2]), int(x.tensors.shape[3])))
            batch = len(x.tensors)
        elif isinstance(x, torch.Tensor):
            self.seen_shapes.append((int(x.shape[2]), int(x.shape[3])))
            batch = x.shape[0]
        else:
            batch = 2
        return {
            "pred_boxes": torch.rand(batch, 300, 4),
            "pred_logits": torch.rand(batch, 300, self.num_classes),
            "pred_masks": torch.rand(batch, 300, 16, 16),
        }

    def export(self):
        """Enable export mode."""
        self._export_mode = True

    def __call__(self, x, targets=None):
        """Make callable for export mode."""
        if self._export_mode:
            batch = x.shape[0] if isinstance(x, torch.Tensor) else 1
            # In export mode, return tuple format
            return (
                torch.rand(batch, 300, 4),  # pred_boxes
                torch.rand(batch, 300, self.num_classes),  # pred_logits
                torch.rand(batch, 300, 16, 16),  # pred_masks
            )
        return self.forward(x, targets)


class DummyEncoder(nn.Module):
    """Dummy encoder with backbone for explain mode testing."""

    def __init__(self) -> None:
        super().__init__()
        self.backbone = DummyBackbone()


class DummyBackbone(nn.Module):
    """Dummy backbone for explain mode testing."""

    def __init__(self) -> None:
        super().__init__()
        self.conv = nn.Conv2d(3, 64, 3, padding=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """Return feature map."""
        return self.conv(x)


class DummyCriterion(nn.Module):
    """Dummy criterion for testing."""

    def __init__(self) -> None:
        super().__init__()
        self.weight_dict = {
            "loss_ce": 1.0,
            "loss_bbox": 5.0,
            "loss_giou": 2.0,
        }

    def forward(self, outputs, targets):
        """Return dummy losses."""
        return {
            "loss_ce": torch.tensor(1.0),
            "loss_bbox": torch.tensor(0.5),
            "loss_giou": torch.tensor(0.3),
        }


class DummyPostprocessor(nn.Module):
    """Dummy postprocessor for testing."""

    def __init__(self) -> None:
        super().__init__()
        self.num_select = 100

    def forward(self, outputs, target_sizes):
        """Return dummy detection results."""
        batch = outputs["pred_logits"].shape[0]
        return [
            {
                "scores": torch.rand(100),
                "boxes": torch.rand(100, 4) * 640,
                "labels": torch.randint(0, 10, (100,)),
                "masks": torch.randint(0, 2, (100, 1, 16, 16)),
            }
            for _ in range(batch)
        ]


class TestRFDETRDetector:
    """Test class for RFDETRDetector."""

    @pytest.fixture
    def rfdetr_detector(self) -> RFDETRDetector:
        """Create RFDETRDetector instance for testing."""
        rfdetr_args = SimpleNamespace(
            resolution=560,
            expanded_scales=True,
            patch_size=16,
            num_windows=4,
        )
        return RFDETRDetector(
            lwdetr_model=DummyLWDETR(num_classes=10),
            criterion=DummyCriterion(),
            postprocessor=DummyPostprocessor(),
            rfdetr_args=rfdetr_args,  # pyrefly: ignore[bad-argument-type]
            input_size=(560, 560),
            multi_scale=False,
        )

    @pytest.fixture
    def targets(self) -> list[dict]:
        """Create dummy targets for testing."""
        return [
            {
                "boxes": torch.tensor([[0.2739, 0.2848, 0.3239, 0.3348], [0.1652, 0.1109, 0.2152, 0.1609]]),
                "labels": torch.tensor([2, 2]),
            },
            {
                "boxes": torch.tensor(
                    [
                        [0.6761, 0.8174, 0.7261, 0.8674],
                        [0.1652, 0.1109, 0.2152, 0.1609],
                        [0.2848, 0.9370, 0.3348, 0.9870],
                    ],
                ),
                "labels": torch.tensor([8, 2, 7]),
            },
        ]

    @pytest.fixture
    def images(self) -> torch.Tensor:
        """Create dummy images for testing."""
        return torch.randn(2, 3, 560, 560)

    def test_init(self, rfdetr_detector: RFDETRDetector) -> None:
        """Test RFDETRDetector initialization."""
        assert rfdetr_detector.input_size == (560, 560)
        assert isinstance(rfdetr_detector.scales, list)
        assert rfdetr_detector.scales == []
        assert rfdetr_detector.lwdetr is not None
        assert rfdetr_detector.criterion is not None
        assert rfdetr_detector.postprocessor is not None

    def test_init_with_multi_scale(self) -> None:
        """Test RFDETRDetector initialization with multi-scale training."""
        rfdetr_args = SimpleNamespace(
            resolution=384,
            expanded_scales=True,
            patch_size=16,
            num_windows=2,
        )
        detector = RFDETRDetector(
            lwdetr_model=DummyLWDETR(),
            criterion=DummyCriterion(),
            postprocessor=DummyPostprocessor(),
            rfdetr_args=rfdetr_args,  # pyrefly: ignore[bad-argument-type]
            input_size=(384, 640),
            multi_scale=True,
        )
        assert detector.input_size == (384, 640)
        assert len(detector.scales) > 0
        assert (384, 640) in detector.scales

    def test_compute_multi_scale_sizes_square_centered_on_actual_size(self) -> None:
        """Square candidates should center on the configured input size, not default resolution."""
        sizes = _compute_multi_scale_sizes(640, 640, expanded_scales=True, patch_size=16, num_windows=2)
        expected = [(s, s) for s in range(480, 801, 32)]
        assert sizes == expected

        compact_sizes = _compute_multi_scale_sizes(384, 384, expanded_scales=False, patch_size=16, num_windows=2)
        assert compact_sizes == [(s, s) for s in range(288, 513, 32)]

    @pytest.mark.parametrize(
        ("height", "width", "patch_size", "num_windows"),
        [
            (384, 640, 16, 2),  # detection (block_size=32)
            (288, 576, 12, 1),  # seg nano (block_size=12)
            (384, 768, 12, 2),  # seg small (block_size=24)
        ],
    )
    def test_compute_multi_scale_sizes_non_square(
        self,
        height: int,
        width: int,
        patch_size: int,
        num_windows: int,
    ) -> None:
        """Non-square candidates preserve aspect ratio, orientation, and block divisibility."""
        block_size = patch_size * num_windows
        sizes = _compute_multi_scale_sizes(
            height,
            width,
            expanded_scales=True,
            patch_size=patch_size,
            num_windows=num_windows,
        )
        assert (height, width) in sizes

        expected_ratio = height / width
        for h, w in sizes:
            assert h % block_size == 0
            assert w % block_size == 0
            assert h >= block_size * 2
            assert w >= block_size * 2
            assert (h < w) == (height < width)
            # Aspect ratio stays within single-block quantization tolerance.
            assert abs((h / w) - expected_ratio) / expected_ratio < 0.06

        # Orientation symmetry: transposing input transposes all candidate sizes.
        transposed = _compute_multi_scale_sizes(
            width,
            height,
            expanded_scales=True,
            patch_size=patch_size,
            num_windows=num_windows,
        )
        assert transposed == [(w, h) for h, w in sizes]

    def test_compute_multi_scale_sizes_clamps_small_inputs(self) -> None:
        """Candidates never drop below 2 * block_size and fall back to input size if tiny."""
        sizes = _compute_multi_scale_sizes(64, 64, expanded_scales=True, patch_size=16, num_windows=2)
        assert all(h >= 64 and w >= 64 for h, w in sizes)
        assert sizes[0] == (64, 64)

        tiny = _compute_multi_scale_sizes(16, 16, expanded_scales=True, patch_size=16, num_windows=2)
        assert tiny == [(16, 16)]

    @pytest.mark.parametrize(
        "input_size",
        [
            (640, 640),  # custom square size != default resolution (384)
            (384, 640),  # non-square landscape
            (640, 384),  # non-square portrait
        ],
    )
    def test_forward_multi_scale_follows_input_size(
        self,
        input_size: tuple[int, int],
        targets: list[dict],
    ) -> None:
        """Training forward resizes based on configured input_size rather than rfdetr_args.resolution."""
        rfdetr_args = SimpleNamespace(
            resolution=384,
            expanded_scales=True,
            patch_size=16,
            num_windows=2,
        )
        lwdetr = DummyLWDETR()
        detector = RFDETRDetector(
            lwdetr_model=lwdetr,
            criterion=DummyCriterion(),
            postprocessor=DummyPostprocessor(),
            rfdetr_args=rfdetr_args,  # pyrefly: ignore[bad-argument-type]
            input_size=input_size,
            multi_scale=True,
        )
        detector.train()

        h, w = input_size
        expected_candidates = set(_compute_multi_scale_sizes(h, w, expanded_scales=True, patch_size=16, num_windows=2))
        batch_images = torch.randn(2, 3, h, w)
        for _ in range(30):
            detector(batch_images, targets)

        assert set(lwdetr.seen_shapes).issubset(expected_candidates)
        assert len(set(lwdetr.seen_shapes)) > 1
        if h != w:
            assert all((sh < sw) == (h < w) for sh, sw in lwdetr.seen_shapes)
        else:
            # Square custom size 640x640 must center on 640, not default resolution 384.
            assert all(sh == sw for sh, sw in lwdetr.seen_shapes)
            assert max(sh for sh, _ in lwdetr.seen_shapes) > 544

        # Eval mode must not resize.
        lwdetr.seen_shapes.clear()
        detector.eval()
        detector(batch_images)
        assert lwdetr.seen_shapes == [input_size]

    def test_postprocess(self, rfdetr_detector: RFDETRDetector) -> None:
        """Test postprocess method."""
        outputs = {
            "pred_logits": torch.randn(2, 300, 10),
            "pred_boxes": torch.randn(2, 300, 4),
            "pred_masks": torch.randn(2, 300, 16, 16),
        }
        original_sizes = [(640, 640), (640, 640)]
        scores, boxes, labels, masks = rfdetr_detector.postprocess(outputs, original_sizes)

        assert isinstance(scores, list)
        assert isinstance(boxes, list)
        assert isinstance(labels, list)
        assert isinstance(masks, list)
        assert len(scores) == 2
        assert len(boxes) == 2
        assert len(labels) == 2
        assert len(masks) == 2

    def test_export(self, rfdetr_detector: RFDETRDetector, images: torch.Tensor) -> None:
        """Test export method."""
        rfdetr_detector.eval()
        # Ensure underlying model is set to export mode if required
        if hasattr(rfdetr_detector.lwdetr, "export"):
            rfdetr_detector.lwdetr.export()  # pyrefly: ignore[not-callable]

        result = rfdetr_detector.export(images)

        # Check that export returned expected tuple
        assert isinstance(result, tuple)
        assert len(result) == 4
        boxes, labels, scores, masks = result
        assert boxes.shape[0] == 2
        assert labels.shape[0] == 2
        assert scores.shape[0] == 2
        assert masks.shape[0] == 2
        # Boxes must be xyxy, not cxcywh
        # In valid xyxy format: x1 <= x2 and y1 <= y2 for all boxes
        assert (boxes[:, :, 0] <= boxes[:, :, 2]).all()
        assert (boxes[:, :, 1] <= boxes[:, :, 3]).all()
        # Default boxes are 4-column xyxy.
        assert boxes.shape[-1] == 4

    def test_export_merge_scores_with_masks(
        self,
        rfdetr_detector: RFDETRDetector,
        images: torch.Tensor,
    ) -> None:
        """``merge_scores=True`` must concat scores into ``boxes`` and drop scores tensor.

        This is the contract required by the OpenVINO ``MaskRCNN`` model_api
        wrapper used by the instance-segmentation export path, which reads
        ``outputs["boxes"][:, 4]`` for the confidence score.
        """
        rfdetr_detector.eval()
        if hasattr(rfdetr_detector.lwdetr, "export"):
            rfdetr_detector.lwdetr.export()  # pyrefly: ignore[not-callable]

        result = rfdetr_detector.export(images, merge_scores=True)

        assert isinstance(result, tuple)
        assert len(result) == 3
        boxes_with_scores, labels, masks = result
        # Boxes must now carry the score in the 5th column.
        assert boxes_with_scores.ndim == 3
        assert boxes_with_scores.shape[0] == 2
        assert boxes_with_scores.shape[-1] == 5
        # Scores (last column) must be in [0, 1] (sigmoid of pred_logits).
        last_col = boxes_with_scores[..., 4]
        assert torch.all(last_col >= 0.0)
        assert torch.all(last_col <= 1.0)
        # xyxy validity on the first 4 columns.
        assert (boxes_with_scores[..., 0] <= boxes_with_scores[..., 2]).all()
        assert (boxes_with_scores[..., 1] <= boxes_with_scores[..., 3]).all()
        assert labels.shape[:2] == boxes_with_scores.shape[:2]
        assert masks.shape[:2] == boxes_with_scores.shape[:2]
