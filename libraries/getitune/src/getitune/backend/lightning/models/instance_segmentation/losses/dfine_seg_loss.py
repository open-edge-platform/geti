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


class DFineSegCriterion(DFINECriterion):
    """Supervise instance masks with the existing per-layer D-FINE query assignments."""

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
            matched = target["masks"][target_idx].unsqueeze(1).float()
            truth.append(f.interpolate(matched, (height, width), mode="bilinear", align_corners=False).squeeze(1))
            boxes.append(target["boxes"][target_idx])
        if not predictions:
            zero = masks.flatten()[:0].sum()
            return {"loss_mask_bce": zero, "loss_mask_dice": zero}

        logits = torch.cat(predictions).float()
        target_masks = torch.cat(truth)
        corners = box_convert(torch.cat(boxes), in_fmt="cxcywh", out_fmt="xyxy")
        x1, y1, x2, y2 = (corners * corners.new_tensor([width, height, width, height])).unbind(-1)
        x1, x2 = x1.clamp(0, width - 1), x2.clamp(1, width)
        y1, y2 = y1.clamp(0, height - 1), y2.clamp(1, height)
        x = torch.arange(width, device=masks.device)
        y = torch.arange(height, device=masks.device)
        inside_x = (x >= x1[:, None]) & (x < x2[:, None])
        inside_y = (y >= y1[:, None]) & (y < y2[:, None])
        inside = inside_x[:, None, :] & inside_y[:, :, None]

        area = ((x2 - x1) * (y2 - y1)).clamp_min(1)
        bce = f.binary_cross_entropy_with_logits(logits, target_masks, reduction="none")
        probs = logits.sigmoid() * inside
        target_masks = target_masks * inside
        overlap = (probs * target_masks).sum((1, 2))
        mass = probs.sum((1, 2)) + target_masks.sum((1, 2))
        return {
            "loss_mask_bce": ((bce * inside).sum((1, 2)) / area).mean(),
            "loss_mask_dice": (1 - (2 * overlap + 1e-6) / (mass + 1e-6)).mean(),
        }
