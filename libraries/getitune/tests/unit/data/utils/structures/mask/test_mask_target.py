# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for mask target computation robustness."""

from __future__ import annotations

import numpy as np
import torch
from torchvision import tv_tensors

from getitune.data.utils.structures.mask.mask_target import mask_target_single


def _proposals(n: int) -> torch.Tensor:
    """Return ``n`` proposals covering the whole 32x32 image."""
    return torch.tensor([[0.0, 0.0, 32.0, 32.0]]).repeat(n, 1)


class TestMaskTargetSingle:
    """Tests for mask_target_single."""

    def test_plain_tensor_masks_produce_correct_count(self) -> None:
        """A plain ``torch.Tensor`` gt_masks must yield one target per proposal.

        Slicing a ``tv_tensors.Mask`` returns a plain ``torch.Tensor`` (losing the
        subclass). Previously mask_target_single returned *zero* targets for such
        inputs, desynchronising the mask prediction/target counts and crashing the
        mask BCE loss with "Target size ... must be the same as input size ...".
        A plain tensor of shape (N, H, W) is a valid mask stack and must be used.
        """
        gt_masks = torch.zeros((2, 32, 32), dtype=torch.uint8)
        gt_masks[0, 4:20, 4:20] = 1
        gt_masks[1, 10:30, 10:30] = 1
        assert not isinstance(gt_masks, tv_tensors.Mask)  # sanity: plain tensor

        pos_proposals = _proposals(3)
        pos_assigned_gt_inds = torch.tensor([0, 1, 0])

        targets = mask_target_single(
            pos_proposals,
            pos_assigned_gt_inds,
            gt_masks,  # type: ignore[arg-type]
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )

        # One target per positive proposal (not zero!), at the requested mask size.
        assert targets.shape == (3, 28, 28)

    def test_tv_tensor_masks_still_work(self) -> None:
        """The normal ``tv_tensors.Mask`` path is unaffected."""
        gt_masks = tv_tensors.Mask(torch.zeros((2, 32, 32), dtype=torch.uint8))
        gt_masks[0, 4:20, 4:20] = 1
        gt_masks[1, 10:30, 10:30] = 1

        targets = mask_target_single(
            _proposals(2),
            torch.tensor([0, 1]),
            gt_masks,
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        assert targets.shape == (2, 28, 28)

    def test_empty_masks_return_zero_targets(self) -> None:
        """An empty mask stack still returns an empty target tensor."""
        gt_masks = tv_tensors.Mask(torch.zeros((0, 32, 32), dtype=torch.uint8))
        targets = mask_target_single(
            _proposals(0),
            torch.zeros((0,), dtype=torch.long),
            gt_masks,
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        assert targets.shape[0] == 0

    def test_empty_masks_with_positive_proposals_keep_count(self) -> None:
        """Empty gt_masks but N positive proposals must yield N (empty) targets.

        ``mask_preds`` is produced for every positive proposal, so returning zero
        targets here would desync the counts and crash the mask loss with
        "Target size ... must be the same as input size ...".
        """
        gt_masks = tv_tensors.Mask(torch.zeros((0, 32, 32), dtype=torch.uint8))
        targets = mask_target_single(
            _proposals(2),
            torch.zeros((2,), dtype=torch.long),
            gt_masks,
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        # One (empty) target per positive proposal, not zero.
        assert targets.shape == (2, 28, 28)

    def test_unsupported_mask_type_keeps_count(self) -> None:
        """A genuinely unsupported gt_masks type must still return N targets.

        Even when the mask type cannot be interpreted, the target count must match
        the number of positive proposals so the mask loss does not crash.
        """
        gt_masks = np.zeros((2, 32, 32), dtype=np.uint8)  # numpy: unsupported type

        targets = mask_target_single(
            _proposals(3),
            torch.tensor([0, 1, 0]),
            gt_masks,  # type: ignore[arg-type]
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        # One (empty) target per positive proposal, keeping counts in sync.
        assert targets.shape == (3, 28, 28)

    def test_polygon_keypoints_rasterized_directly_to_crops(self) -> None:
        """``tv_tensors.KeyPoints`` gt_masks rasterize directly into proposal crops."""
        from getitune.data.entity.polygons import pad_polygons
        from getitune.data.entity.rasterization import rasterize

        poly = pad_polygons(
            [
                torch.tensor([[4.0, 4.0], [24.0, 4.0], [24.0, 24.0], [4.0, 24.0]], dtype=torch.float32),
                torch.tensor([[10.0, 10.0], [30.0, 10.0], [30.0, 30.0], [10.0, 30.0]], dtype=torch.float32),
            ],
            canvas_size=(32, 32),
        )
        # Include an out-of-bounds proposal to verify clipping to img_shape.
        pos_proposals = torch.tensor(
            [
                [-4.0, -4.0, 36.0, 36.0],
                [8.0, 8.0, 32.0, 32.0],
            ],
            dtype=torch.float32,
        )
        pos_assigned_gt_inds = torch.tensor([0, 1], dtype=torch.long)

        poly_targets = mask_target_single(
            pos_proposals,
            pos_assigned_gt_inds,
            poly,
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        dense_targets = mask_target_single(
            pos_proposals,
            pos_assigned_gt_inds,
            rasterize(poly, canvas_size=(32, 32), dtype=torch.uint8),
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )

        assert poly_targets.shape == (2, 28, 28)
        assert poly_targets.dtype == torch.float32
        intersection = ((poly_targets > 0.5) & (dense_targets > 0.5)).float().sum(dim=(1, 2))
        union = ((poly_targets > 0.5) | (dense_targets > 0.5)).float().sum(dim=(1, 2))
        assert (intersection / union > 0.85).all()

    def test_polygon_keypoints_zero_proposals_and_none_gt(self) -> None:
        """Polygon path handles zero positive proposals and ``None`` gt_masks."""
        from getitune.data.entity.polygons import pad_polygons

        poly = pad_polygons(
            [torch.tensor([[4.0, 4.0], [20.0, 4.0], [20.0, 20.0], [4.0, 20.0]], dtype=torch.float32)],
            canvas_size=(32, 32),
        )
        empty_targets = mask_target_single(
            torch.zeros((0, 4), dtype=torch.float32),
            torch.zeros((0,), dtype=torch.long),
            poly,
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        assert empty_targets.shape == (0, 28, 28)

        none_targets = mask_target_single(
            _proposals(2),
            torch.zeros((2,), dtype=torch.long),
            None,
            mask_size=[28, 28],
            meta_info={"img_shape": (32, 32)},
        )
        assert none_targets.shape == (2, 28, 28)
        assert (none_targets == 0).all()

    def test_polygon_keypoints_clipped_to_source_canvas_in_padded_batch(self) -> None:
        """Out-of-canvas vertices must not paint into stack_batch padding when proposals exceed polygon canvas."""
        from getitune.data.entity.polygons import pad_polygons
        from getitune.data.entity.rasterization import rasterize

        # Polygon sits on a 16x16 canvas but carries vertices extending to x=24 (as after a native crop).
        poly = pad_polygons(
            [torch.tensor([[8.0, 2.0], [24.0, 2.0], [24.0, 14.0], [8.0, 14.0]], dtype=torch.float32)],
            canvas_size=(16, 16),
        )
        # stack_batch padded the image to (16, 24); proposal spans the full padded width.
        pos_proposals = torch.tensor([[0.0, 0.0, 24.0, 16.0]], dtype=torch.float32)
        pos_assigned_gt_inds = torch.tensor([0], dtype=torch.long)

        poly_targets = mask_target_single(
            pos_proposals,
            pos_assigned_gt_inds,
            poly,
            mask_size=[16, 24],
            meta_info={"img_shape": (16, 24)},
        )
        # Equivalent dense mask is rasterized on (16, 16) and zero-padded to (16, 24).
        dense_src = rasterize(poly, canvas_size=(16, 16), dtype=torch.uint8)
        dense_padded = torch.nn.functional.pad(dense_src, (0, 8, 0, 0), value=0)
        dense_targets = mask_target_single(
            pos_proposals,
            pos_assigned_gt_inds,
            tv_tensors.Mask(dense_padded),
            mask_size=[16, 24],
            meta_info={"img_shape": (16, 24)},
        )

        assert torch.equal(poly_targets, dense_targets)
        assert (poly_targets[0, :, 16:] == 0.0).all()
        assert (poly_targets[0, 2:14, 8:16] == 1.0).all()
