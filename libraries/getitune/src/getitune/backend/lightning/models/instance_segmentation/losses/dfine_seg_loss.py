# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Box-cropped mask losses for D-FINE-seg, adapted from https://github.com/ArgoHA/D-FINE-seg."""

from __future__ import annotations

from typing import TYPE_CHECKING

import torch
from torch import Tensor
from torch.nn import functional as f
from torchvision.ops import box_convert

from getitune.backend.lightning.models.detection.losses.dfine_loss import DFINECriterion

if TYPE_CHECKING:
    from collections.abc import Callable


def mask_box_support(boxes: Tensor, height: int, width: int) -> Tensor:
    """Select mask cells intersecting each normalized CXCYWH box."""
    # Scale before subtracting half-widths to keep grid-aligned edges on their cell boundaries.
    grid_boxes = boxes.float() * boxes.new_tensor([width, height, width, height], dtype=torch.float32)
    x1, y1, x2, y2 = box_convert(grid_boxes, in_fmt="cxcywh", out_fmt="xyxy").unsqueeze(-2).unbind(-1)
    x = torch.arange(width, device=boxes.device)
    y = torch.arange(height, device=boxes.device)
    inside_x = (x + 1 > x1) & (x < x2) & (x1 < x2)
    inside_y = (y + 1 > y1) & (y < y2) & (y1 < y2)
    return inside_x.unsqueeze(-2) & inside_y.unsqueeze(-1)


def _resize_target_masks(masks: Tensor, size: tuple[int, int]) -> Tensor:
    if masks.shape[-2:] == size:
        return masks.float()
    return f.interpolate(masks.unsqueeze(1).float(), size, mode="bilinear", align_corners=False).squeeze(1)


class DFineSegCriterion(DFINECriterion):
    """Use D-FINE class and box costs for matching, then supervise masks on matched queries.

    Mask BCE and Dice contribute to training only after assignment. The fine-tuning
    recipe uses the same learning rate for the backbone and prediction heads.
    """

    def __init__(self, num_classes: int) -> None:
        super().__init__(
            weight_dict={
                "loss_vfl": 1,
                "loss_bbox": 5,
                "loss_giou": 2,
                "loss_fgl": 0.15,
                "loss_ddf": 1.5,
                "loss_mask_bce": 1,
                "loss_mask_dice": 1,
            },
            alpha=0.75,
            num_classes=num_classes,
        )

    @property
    # The base annotation declares one item, but its getter returns three losses.
    def _available_losses(self) -> tuple[Callable, ...]:  # pyrefly: ignore[bad-override]
        return (*super()._available_losses, self.loss_masks)

    def forward(self, outputs: dict[str, Tensor], targets: list[dict[str, Tensor]]) -> dict[str, Tensor]:
        """Resize each instance once for regular, auxiliary and denoising queries."""
        height, width = outputs["pred_masks"].shape[-2:]
        targets = [{**t, "masks": _resize_target_masks(t["masks"], (height, width))} for t in targets]
        return super().forward(outputs, targets)

    @staticmethod
    def loss_masks(
        outputs: dict[str, Tensor],
        targets: list[dict[str, Tensor]],
        indices: list[tuple[Tensor, Tensor]],
        num_boxes: float,  # noqa: ARG004
    ) -> dict[str, Tensor]:
        """Average BCE and Dice over matched instances, restricting each loss to its target box."""
        if "pred_masks" not in outputs:
            return {}
        masks = outputs["pred_masks"]
        height, width = masks.shape[-2:]
        predictions, truth, boxes = [], [], []
        for batch_idx, (query_idx, target_idx) in enumerate(indices):
            if target_idx.numel() == 0:
                continue
            target = targets[batch_idx]
            predictions.append(masks[batch_idx, query_idx])
            truth.append(_resize_target_masks(target["masks"], (height, width))[target_idx])
            boxes.append(target["boxes"][target_idx])
        if not predictions:
            zero = masks.flatten()[:0].sum()
            return {"loss_mask_bce": zero, "loss_mask_dice": zero}

        logits = torch.cat(predictions).float()
        target_masks = torch.cat(truth)
        inside = mask_box_support(torch.cat(boxes), height, width)
        area = inside.sum((1, 2)).clamp_min(1)
        bce = f.binary_cross_entropy_with_logits(logits, target_masks, reduction="none")
        probs = logits.sigmoid() * inside
        target_masks = target_masks * inside
        overlap = (probs * target_masks).sum((1, 2))
        mass = probs.sum((1, 2)) + target_masks.sum((1, 2))
        return {
            "loss_mask_bce": ((bce * inside).sum((1, 2)) / area).mean(),
            "loss_mask_dice": (1 - (2 * overlap + 1e-6) / (mass + 1e-6)).mean(),
        }
