# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""D-FINE-seg S network tests."""

import torch

from getitune.backend.lightning.models.instance_segmentation.losses.dfine_seg_loss import DFineSegCriterion
from getitune.backend.lightning.models.instance_segmentation.segmentors.dfine_seg import DFineSegS


def test_eval_masks_align_with_detection_queries():
    model = DFineSegS(num_classes=3, input_size=(128, 160)).eval()
    images = torch.randn(2, 3, 128, 160)
    with torch.no_grad():
        output = model(images)
    assert output["pred_logits"].shape == (2, 300, 3)
    assert output["pred_boxes"].shape == (2, 300, 4)
    masks = output["pred_masks"]
    assert masks.shape == (2, 300, 32, 40)
    assert torch.all((masks >= 0) & (masks <= 1))
    assert not torch.equal(masks[:, 0], masks[:, 1])


def test_mask_gradients_with_denoising_and_auxiliary_queries():
    model = DFineSegS(num_classes=3, input_size=(128, 128)).train()
    targets = [{"labels": torch.tensor([1]), "boxes": torch.tensor([[0.5, 0.5, 0.4, 0.4]])}]
    masks = torch.zeros(1, 128, 128)
    masks[:, 40:88, 40:88] = 1
    targets[0]["masks"] = masks
    output = model(torch.randn(1, 3, 128, 128), targets)
    assert len(output["aux_outputs"]) == 2
    assert len(output["dn_outputs"]) == 3
    dn_queries, regular_queries = output["dn_meta"]["dn_num_split"]
    assert regular_queries == 300
    for layer in [output, *output["aux_outputs"]]:
        assert layer["pred_masks"].shape == (1, regular_queries, 32, 32)
    for layer in output["dn_outputs"]:
        assert layer["pred_masks"].shape == (1, dn_queries, 32, 32)

    losses = DFineSegCriterion(num_classes=3)(output, targets)
    for suffix in ("", "_aux_0", "_aux_1", "_dn_0", "_dn_1", "_dn_2"):
        assert losses["loss_mask_dice" + suffix] > 0
        assert losses["loss_mask_bce" + suffix] > 0
    sum(losses.values()).backward()
    for weight in (model.decoder.mask_head.layers[-1].weight, model.decoder.mask_decoder.up_conv.weight):
        assert weight.grad is not None
        assert torch.isfinite(weight.grad).all()
        assert weight.grad.abs().sum() > 0


def test_mask_loss_skips_unmatched_queries_and_pixels_outside_box():
    masks = torch.zeros(1, 2, 4, 6, requires_grad=True)
    targets = [{"masks": torch.ones(1, 8, 12), "boxes": torch.tensor([[0.5, 0.5, 1 / 3, 0.5]])}]
    matches = [(torch.tensor([1]), torch.tensor([0]))]
    losses = DFineSegCriterion.loss_masks({"pred_masks": masks}, targets, matches, 1)
    sum(losses.values()).backward()
    expected = torch.zeros_like(masks, dtype=torch.bool)
    expected[0, 1, 1:3, 2:4] = True
    assert torch.equal(masks.grad != 0, expected)


def test_mask_loss_without_matches_keeps_gradient():
    masks = torch.randn(1, 3, 4, 4, requires_grad=True)
    empty = torch.empty(0, dtype=torch.long)
    losses = DFineSegCriterion.loss_masks({"pred_masks": masks}, [{}], [(empty, empty)], 0)
    loss = sum(losses.values())
    assert loss.item() == 0
    loss.backward()
    assert torch.equal(masks.grad, torch.zeros_like(masks))
