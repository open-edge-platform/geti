# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""D-FINE-seg S network tests."""

from unittest.mock import patch

import pytest
import torch
from model_api.models.utils import calculate_nms
from torch.nn import functional as f
from torchvision import tv_tensors

from getitune.backend.lightning.models.instance_segmentation.losses.dfine_seg_loss import DFineSegCriterion
from getitune.backend.lightning.models.instance_segmentation.segmentors.dfine_seg import DFineSegS
from getitune.data.entity.base import BatchLoss, ImageInfo
from getitune.data.entity.sample import PredictionBatch, SampleBatch
from getitune.models import DFineSeg
from getitune.types.task import TaskType
from getitune.utils.recipes import list_models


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

    with patch.object(f, "interpolate", wraps=f.interpolate) as resize:
        losses = DFineSegCriterion(num_classes=3)(output, targets)
    resize.assert_called_once()
    assert resize.call_args.args[0].shape == (1, 1, 128, 128)
    assert resize.call_args.kwargs["mode"] == "bilinear"
    assert resize.call_args.kwargs["align_corners"] is False
    for suffix in ("", "_aux_0", "_aux_1", "_dn_0", "_dn_1", "_dn_2"):
        assert losses["loss_mask_dice" + suffix] > 0
        assert losses["loss_mask_bce" + suffix] > 0
    torch.stack(list(losses.values())).sum().backward()
    weights = dict(model.named_parameters())
    for name in ("decoder.mask_head.layers.2.weight", "decoder.mask_decoder.up_conv.weight"):
        grad = weights[name].grad
        assert grad is not None
        assert torch.isfinite(grad).all()
        assert grad.abs().sum() > 0


def test_mask_loss_skips_unmatched_queries_and_pixels_outside_box():
    masks = torch.zeros(1, 2, 4, 6, requires_grad=True)
    targets = [{"masks": torch.ones(1, 8, 12), "boxes": torch.tensor([[0.5, 0.5, 1 / 3, 0.5]])}]
    matches = [(torch.tensor([1]), torch.tensor([0]))]
    losses = DFineSegCriterion.loss_masks({"pred_masks": masks}, targets, matches, 1)
    torch.stack(list(losses.values())).sum().backward()
    expected = torch.zeros_like(masks, dtype=torch.bool)
    expected[0, 1, 1:3, 2:4] = True
    assert masks.grad is not None
    assert torch.equal(masks.grad != 0, expected)


def test_mask_loss_without_matches_keeps_gradient():
    masks = torch.randn(1, 3, 4, 4, requires_grad=True)
    empty = torch.empty(0, dtype=torch.long)
    losses = DFineSegCriterion.loss_masks({"pred_masks": masks}, [{}], [(empty, empty)], 0)
    loss = torch.stack(list(losses.values())).sum()
    assert loss.item() == 0
    loss.backward()
    assert masks.grad is not None
    assert torch.equal(masks.grad, torch.zeros_like(masks))


def test_lightning_model_returns_training_losses():
    model = DFineSeg(label_info=3, data_input_params={"input_size": (128, 160)}, pretrained=False)
    masks = torch.zeros(1, 128, 160, dtype=torch.bool)
    masks[:, 32:88, 40:120] = True
    batch = SampleBatch(
        images=torch.rand(1, 3, 128, 160),
        imgs_info=[
            ImageInfo(img_idx=0, img_shape=(128, 160), ori_shape=(128, 160)),  # pyrefly: ignore[no-matching-overload]
        ],
        bboxes=[
            tv_tensors.BoundingBoxes(  # pyrefly: ignore[no-matching-overload]
                [[40.0, 32.0, 120.0, 88.0]], format="XYXY", canvas_size=(128, 160)
            ),
        ],
        labels=[torch.tensor([1])],
        masks=[tv_tensors.Mask(masks)],
    )
    output = model(batch)
    assert isinstance(output, BatchLoss)
    assert output["loss_mask_bce"] > 0
    assert output["loss_mask_dice"] > 0


def test_lightning_recipe_discovery_and_batched_inference():
    assert "dfine_seg_s" in list_models(task=TaskType.INSTANCE_SEGMENTATION)
    model = DFineSeg(label_info=3, data_input_params={"input_size": (128, 160)}, pretrained=False).eval()
    images = torch.rand(2, 3, 128, 160)
    batch = SampleBatch(
        images=images,
        imgs_info=[
            ImageInfo(img_idx=i, img_shape=(128, 160), ori_shape=(96, 192))  # pyrefly: ignore[no-matching-overload]
            for i in range(2)
        ],
    )
    with torch.inference_mode():
        predictions = model(batch)
        exported = model.forward_for_tracing(images)
    assert isinstance(predictions, PredictionBatch)
    assert predictions.masks is not None
    assert predictions.bboxes is not None
    assert predictions.labels is not None
    assert [mask.shape for mask in predictions.masks] == [(100, 96, 192), (100, 96, 192)]
    assert exported["boxes"].shape == (2, 100, 5)
    assert exported["masks"].shape == (2, 100, 32, 40)
    torch.testing.assert_close(torch.stack(predictions.labels), exported["labels"])
    scale = torch.tensor([192 / 160, 96 / 128, 192 / 160, 96 / 128])
    boxes = torch.stack([box.as_subclass(torch.Tensor) for box in predictions.bboxes])
    torch.testing.assert_close(boxes, exported["boxes"][..., :4] * scale)


def test_rectangular_decoder_keeps_configured_grid_when_loading_checkpoint():
    model = DFineSegS(num_classes=1, input_size=(320, 1280))
    decoder = model.decoder
    expected, valid = decoder._generate_anchors()
    square, square_valid = decoder._generate_anchors([[80, 80], [40, 40], [20, 20]])
    assert square.shape == expected.shape
    assert not torch.equal(square, expected)
    state = model.state_dict()
    state.update({"decoder.anchors": square, "decoder.valid_mask": square_valid})
    model.load_state_dict(state, strict=True)
    torch.testing.assert_close(decoder.get_buffer("anchors"), expected)
    torch.testing.assert_close(decoder.get_buffer("valid_mask"), valid)


def test_one_pixel_instance_has_soft_target_and_matching_prediction_crop():
    logits = torch.zeros(1, 1, 4, 4, requires_grad=True)
    mask = torch.zeros(1, 16, 16)
    mask[:, 5, 5] = 1
    box = torch.tensor([[5.5 / 16, 5.5 / 16, 1 / 16, 1 / 16]])
    matches = [(torch.tensor([0]), torch.tensor([0]))]
    losses = DFineSegCriterion.loss_masks({"pred_masks": logits}, [{"masks": mask, "boxes": box}], matches, 1)
    assert all(value > 0 for value in losses.values())
    losses["loss_mask_bce"].backward()
    assert logits.grad is not None
    # Bilinear sampling assigns 1/4 foreground coverage to the only intersecting cell.
    torch.testing.assert_close(logits.grad[0, 0, 1, 1], torch.tensor(0.25), atol=1e-5, rtol=0)
    outputs = {
        "pred_logits": torch.ones(1, 100, 1),
        "pred_boxes": box.expand(1, 100, 4),
        "pred_masks": torch.ones(1, 100, 4, 4),
    }
    _, _, _, selected = DFineSeg._select_predictions(outputs)
    torch.testing.assert_close(selected[0, 0].bool(), logits.grad[0, 0] != 0)


def test_predict_filters_before_restoring_masks_and_export_keeps_overlapping_instances():
    model = DFineSeg(label_info=1, data_input_params={"input_size": (128, 160)}, pretrained=False).eval()
    batch = model.get_dummy_input()
    outputs = {
        "pred_logits": torch.full((1, 100, 1), -10.0),
        "pred_boxes": torch.tensor([0.5, 0.5, 0.5, 0.5]).expand(1, 100, 4),
        "pred_masks": torch.ones(1, 100, 32, 40),
    }
    outputs["pred_logits"][0, :2, 0] = torch.tensor([3.0, 4.0])
    with patch.object(model.model, "forward", return_value=outputs), patch.object(
        model, "_restore_masks", wraps=model._restore_masks
    ) as restore:
        result = model.predict_step(batch, 0)
        assert restore.call_args.args[0].shape[0] == 2
        assert result.scores is not None
        assert result.scores[0].numel() == 2
        assert isinstance(batch.images, torch.Tensor)
        traced = model.forward_for_tracing(batch.images)
        keep = traced["boxes"][0, :, 4] > model.best_confidence_threshold
        boxes_scores = traced["boxes"][0, keep].numpy()
        params = model._export_parameters
        assert params.optimization_config["model_type"] == "transformer"
        assert params.optimization_config["ignored_scope"]["patterns"] == [r".*mask_decoder.*", r".*mask_head.*"]
        nms_execute = params.nms_execute
        assert nms_execute is False
        indices = calculate_nms(
            boxes_scores[:, :4],
            boxes_scores[:, 4],
            traced["labels"][0, keep].numpy(),
            execute_nms=nms_execute,
        )
        torch.testing.assert_close(torch.from_numpy(boxes_scores[indices, 4]), result.scores[0])
        outputs["pred_logits"].fill_(-10)
        empty = model.predict_step(batch, 0)
        assert empty.masks is not None
        assert empty.masks[0].shape == (0, 128, 160)


def test_mask_chunks_match_dense_padded_resize(monkeypatch):
    masks = torch.rand(5, 8, 12)
    size = (13, 27)
    monkeypatch.setattr(
        "getitune.backend.lightning.models.instance_segmentation.dfine_seg._MASK_RESIZE_BYTES", 2 * 32 * 48 * 4
    )
    padded = f.interpolate(masks[None], (32, 48), mode="bilinear", align_corners=False)
    expected = f.interpolate(padded[..., 2:29, 4:42], size, mode="bilinear", align_corners=False)[0] > 0.5
    with patch.object(f, "interpolate", wraps=f.interpolate) as resize:
        result = DFineSeg._restore_masks(masks, (32, 48), size, (4, 2, 6, 3))
    assert max(call.args[0].shape[1] for call in resize.call_args_list) == 2
    torch.testing.assert_close(result, expected)


def test_unsupported_input_size_and_explanations():
    with pytest.raises(ValueError, match="189 candidates for 300 queries"):
        DFineSeg(label_info=1, data_input_params={"input_size": (96, 96)}, pretrained=False)
    model = DFineSeg(label_info=1, pretrained=False).eval()
    model.explain_mode = True
    with pytest.raises(NotImplementedError, match="does not support explanations"):
        model.predict_step(model.get_dummy_input(), 0)
    with pytest.raises(NotImplementedError, match="does not support explanations"):
        _ = model._exporter
