# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for RF-DETR instance segmentation model."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import openvino as ov
import pytest
import torch

from getitune.backend.lightning.exporter.native import LightningModelExporter
from getitune.backend.lightning.models.base import DataInputParams
from getitune.backend.lightning.models.common.rfdetr_mixin import RFDETRMixin
from getitune.backend.lightning.models.instance_segmentation.rfdetr_inst import RFDETRInst
from getitune.data.entity import PredictionBatch
from getitune.types.export import ExportFormat

if TYPE_CHECKING:
    from rfdetr.models.lwdetr import LWDETR


class TestRFDETRInst:
    """Test class for RF-DETR instance segmentation model."""

    def test_init(self) -> None:
        """Test RF-DETR instance segmentation model initialization."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            pretrained=False,
        )
        assert model.model_name == "rfdetr_seg_n"
        assert model.num_classes == 3
        assert model.reset_pretrained_class_bias is True

    @pytest.mark.parametrize("reset_class_bias", [True, False])
    def test_pretrained_class_bias_reset(self, reset_class_bias: bool, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test the constructor controls post-load classification bias resets."""
        loaded: list[LWDETR] = []

        def load_weights(lwdetr: LWDETR, config: object) -> None:
            loaded.append(lwdetr)
            torch.nn.init.constant_(lwdetr.class_embed.bias, 2.0)
            if lwdetr.two_stage:
                for enc_cls_embed in lwdetr.transformer.enc_out_class_embed:
                    torch.nn.init.constant_(enc_cls_embed.bias, 3.0)

        monkeypatch.setattr("getitune.backend.lightning.models.common.rfdetr_mixin.load_pretrain_weights", load_weights)
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            pretrained=True,
            pretrained_weights=Path("weights.pth"),
            reset_pretrained_class_bias=reset_class_bias,
        )

        assert len(loaded) == 1
        lwdetr = loaded[0]
        assert model.reset_pretrained_class_bias is reset_class_bias
        expected_decoder = 2.0 if reset_class_bias is False else 0.0
        torch.testing.assert_close(lwdetr.class_embed.bias, torch.full_like(lwdetr.class_embed.bias, expected_decoder))
        if lwdetr.two_stage:
            expected_encoder = 3.0 if reset_class_bias is False else 0.0
            for enc_cls_embed in lwdetr.transformer.enc_out_class_embed:
                torch.testing.assert_close(enc_cls_embed.bias, torch.full_like(enc_cls_embed.bias, expected_encoder))

    def test_create_model(self) -> None:
        """Test RF-DETR instance segmentation model creation."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=10,
            pretrained=False,
        )
        created_model = model._create_model()
        assert created_model is not None
        assert isinstance(created_model, torch.nn.Module)

        # Check if the model has the expected components
        assert hasattr(created_model, "lwdetr")
        assert hasattr(created_model, "criterion")
        assert hasattr(created_model, "postprocessor")

    def test_default_preprocessing_params(self) -> None:
        """Test default preprocessing parameters for RF-DETR instance segmentation."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            pretrained=False,
        )

        # Check that default params use 0-1 range normalization
        default_params = model._default_preprocessing_params
        assert "rfdetr_seg_n" in default_params
        assert default_params["rfdetr_seg_n"].input_size == (312, 312)
        # ImageNet mean in 0-1 range
        assert default_params["rfdetr_seg_n"].mean == (0.485, 0.456, 0.406)
        assert default_params["rfdetr_seg_n"].std == (0.229, 0.224, 0.225)

    def test_optimizer_configuration(self) -> None:
        """Test that optimizer configuration is properly set."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=5,
            pretrained=False,
        )

        # Test configure_optimizers method
        optimizers, schedulers = model.configure_optimizers()

        assert len(optimizers) == 1
        assert isinstance(optimizers[0], torch.optim.Optimizer)
        assert len(schedulers) > 0
        assert isinstance(schedulers, list)

        # Check that parameter groups are properly configured
        param_groups = optimizers[0].param_groups
        assert len(param_groups) > 0

    def test_loss_computation(self, fxt_instance_seg_batch) -> None:
        """Test RF-DETR instance segmentation loss computation in training mode."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            data_input_params=DataInputParams((312, 312), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            pretrained=False,
        )

        # Move model to CPU for unit tests
        model = model.cpu()

        # Adjust batch images to match input size
        fxt_instance_seg_batch.images = [
            torch.randn(3, 312, 312),
            torch.randn(3, 312, 312),
        ]

        # Set model to training mode
        model.train()

        # Forward pass should return loss dictionary
        output = model(fxt_instance_seg_batch)

        # Check that output contains loss components
        assert isinstance(output, dict)
        # RF-DETR segmentation should have mask losses in addition to detection losses
        assert any("loss" in key for key in output)

        # Check that loss values are not None and are valid tensors
        for key, value in output.items():
            if "loss" in key:
                assert value is not None
                assert isinstance(value, torch.Tensor)
                assert not torch.isnan(value)
                assert not torch.isinf(value)

    def test_predict(self, fxt_instance_seg_batch) -> None:
        """Test RF-DETR instance segmentation prediction in evaluation mode."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            data_input_params=DataInputParams((312, 312), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            pretrained=False,
        )

        # Move model to CPU for unit tests
        model = model.cpu()

        # Adjust batch images to match input size
        fxt_instance_seg_batch.images = [
            torch.randn(3, 312, 312),
            torch.randn(3, 312, 312),
        ]

        # Set model to evaluation mode
        model.eval()

        # Forward pass should return predictions
        output = model(fxt_instance_seg_batch)

        # Check that output is PredictionBatch with masks
        assert isinstance(output, PredictionBatch)
        assert output.batch_size == 2
        assert output.masks is not None
        assert len(output.masks) == 2

    def test_export(self) -> None:
        """Test RF-DETR instance segmentation export functionality."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            pretrained=False,
        )

        # Move model to CPU for unit tests
        model = model.cpu()

        # Set model to evaluation mode
        model.eval()

        # Test export forward pass
        output = model.forward_for_tracing(torch.randn(1, 3, 312, 312))
        # Should return dict with boxes, labels, masks where ``boxes`` has scores
        # concatenated as the 5th column to match the OpenVINO ``MaskRCNN``
        # model_api wrapper's expectation of ``boxes[:, 4]`` being the score.
        assert isinstance(output, dict)
        assert len(output) == 3
        boxes = output["boxes"]
        labels = output["labels"]
        masks = output["masks"]
        assert boxes.ndim == 3
        assert boxes.shape[-1] == 5  # x1, y1, x2, y2, score
        assert labels.shape[:2] == boxes.shape[:2]
        assert masks.shape[:2] == boxes.shape[:2]

    def test_exporter_output_names(self) -> None:
        """Exporter must publish ``boxes``/``labels``/``masks`` (no standalone ``scores``)."""
        model = RFDETRInst(model_name="rfdetr_seg_n", label_info=3, pretrained=False)
        exporter = model._exporter
        assert isinstance(exporter, LightningModelExporter)
        assert exporter.output_names == ["boxes", "labels", "masks"]
        onnx_cfg = exporter.onnx_export_configuration
        assert onnx_cfg["output_names"] == ["boxes", "labels", "masks"]

    def test_predict_after_export_restore(self, fxt_instance_seg_batch) -> None:
        """Inference must work after export() + _restore_forward_methods().

        Regression test for a bug where ``TransformerDecoder._export`` was not
        reset by ``_restore_forward_methods`` because the decoder has no
        ``_forward_origin``.  The lingering flag made the decoder return a 3-D
        tensor instead of 4-D, crashing the segmentation head's einsum.
        """
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            data_input_params=DataInputParams((312, 312), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            pretrained=False,
        )
        model = model.cpu()
        model.eval()

        fxt_instance_seg_batch.images = [
            torch.randn(3, 312, 312),
            torch.randn(3, 312, 312),
        ]

        # Simulate what RFDETRMixin.export() does: export then restore.
        lwdetr = model.model.lwdetr  # pyrefly: ignore[missing-attribute]
        lwdetr.export()  # pyrefly: ignore[missing-attribute]
        RFDETRMixin._restore_forward_methods(lwdetr)  # pyrefly: ignore[bad-argument-type]

        # Verify the decoder flag was cleared.
        assert not lwdetr.transformer.decoder._export  # pyrefly: ignore[missing-attribute]

        # Inference must succeed after the round-trip.
        output = model(fxt_instance_seg_batch)
        assert isinstance(output, PredictionBatch)
        assert output.masks is not None

    @pytest.mark.parametrize("input_size", [(432, 432), (312, 384)])
    def test_export_openvino_then_onnx_non_default_sizes(
        self,
        input_size: tuple[int, int],
        tmp_path: Path,
    ) -> None:
        """Sequential OpenVINO + ONNX export must succeed for non-default square and non-square sizes."""
        with torch.random.fork_rng():
            torch.manual_seed(0)
            model = RFDETRInst(
                model_name="rfdetr_seg_n",
                label_info=3,
                data_input_params=DataInputParams(input_size, (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)),
                pretrained=False,
            )
            dummy_input = torch.randn(1, 3, *input_size)
        model = model.cpu().eval()

        backbone_encoder = model.model.lwdetr.backbone[0].encoder  # pyrefly: ignore[missing-attribute]
        orig_shape = backbone_encoder.shape
        orig_pe = backbone_encoder.encoder.embeddings.position_embeddings
        assert "interpolate_pos_encoding" not in backbone_encoder.encoder.embeddings.__dict__
        orig_state_dict = {k: v.clone() for k, v in model.state_dict().items()}

        ov_path = model.export(tmp_path, "model_ov", ExportFormat.OPENVINO)
        assert ov_path.exists()
        assert backbone_encoder.shape == orig_shape
        assert backbone_encoder.encoder.embeddings.position_embeddings is orig_pe
        assert "interpolate_pos_encoding" not in backbone_encoder.encoder.embeddings.__dict__

        # Reloading state_dict between exports (as LightningEngine.export does) must succeed.
        model.load_state_dict(orig_state_dict)

        onnx_path = model.export(tmp_path, "model_onnx", ExportFormat.ONNX)
        assert onnx_path.exists()
        assert backbone_encoder.shape == orig_shape
        assert backbone_encoder.encoder.embeddings.position_embeddings is orig_pe
        assert "interpolate_pos_encoding" not in backbone_encoder.encoder.embeddings.__dict__

        with torch.no_grad():
            expected = model.forward_for_tracing(dummy_input)

        core = ov.Core()
        expected_key = torch.cat([expected["boxes"][0, :, :4], expected["labels"][0, :, None].float() * 1000], dim=-1)
        for exported_path in (ov_path, onnx_path):
            compiled = core.compile_model(str(exported_path), "CPU", {"INFERENCE_PRECISION_HINT": "f32"})
            exported_out = compiled({0: dummy_input.numpy()})
            boxes = torch.from_numpy(exported_out[compiled.output("boxes")])
            labels = torch.from_numpy(exported_out[compiled.output("labels")])
            masks = torch.from_numpy(exported_out[compiled.output("masks")])

            # Scores are sorted descending; compare directly without permutation.
            torch.testing.assert_close(boxes[:, :, 4], expected["boxes"][:, :, 4], rtol=1e-3, atol=1e-4)

            # Match rows 1-to-1 by (box coords, label) to tolerate benign float32 tie swaps in top-k.
            exported_key = torch.cat([boxes[0, :, :4], labels[0, :, None].float() * 1000], dim=-1)
            perm = torch.cdist(expected_key, exported_key, p=1).argmin(dim=1)
            assert torch.equal(perm.sort().values, torch.arange(len(perm)))
            torch.testing.assert_close(boxes[:, perm], expected["boxes"], rtol=1e-3, atol=1e-3)
            assert torch.equal(labels[:, perm], expected["labels"])
            torch.testing.assert_close(masks[:, perm], expected["masks"], rtol=1e-3, atol=1e-3)

    def test_customize_inputs(self, fxt_instance_seg_batch) -> None:
        """Test input customization for RF-DETR format."""
        model = RFDETRInst(
            model_name="rfdetr_seg_n",
            label_info=3,
            pretrained=False,
        )

        customized = model._customize_inputs(fxt_instance_seg_batch)

        # Check that customized inputs have the expected format
        assert "images" in customized
        assert "targets" in customized
        assert isinstance(customized["targets"], list)
        assert len(customized["targets"]) == fxt_instance_seg_batch.batch_size

        # Check target structure
        for target in customized["targets"]:
            assert "boxes" in target
            assert "labels" in target
            assert "masks" in target
            assert "size" in target
            assert "orig_size" in target

    def test_customize_inputs_aligns_mismatched_annotation_counts(self) -> None:
        """Mismatched per-image boxes/labels/masks are aligned to a common count.

        Regression test for a crash inside the RF-DETR Hungarian matcher
        (``RuntimeError: The size of tensor a (N) must match the size of tensor
        b (M) ...``) that occurred when a geometric/tiling transform dropped one
        annotation type (e.g. boxes) without dropping the paired masks. The
        criterion concatenates boxes/labels/masks per target and requires their
        counts to match, so ``_customize_inputs`` must align them.
        """
        from torchvision import tv_tensors

        from getitune.data.entity.base import ImageInfo
        from getitune.data.entity.sample import SampleBatch

        model = RFDETRInst(model_name="rfdetr_seg_n", label_info=3)

        # Image 0: 1 box / 1 label but 3 masks (masks not dropped with boxes).
        # Image 1: 2 masks / 2 labels but only 1 box.
        batch = SampleBatch(
            images=torch.stack([torch.randn(3, 320, 320), torch.randn(3, 320, 320)]),
            bboxes=[
                tv_tensors.BoundingBoxes(  # pyrefly: ignore[no-matching-overload]
                    torch.tensor([[10, 10, 50, 50]], dtype=torch.float32),
                    format=tv_tensors.BoundingBoxFormat.XYXY,
                    canvas_size=(320, 320),
                ),
                tv_tensors.BoundingBoxes(  # pyrefly: ignore[no-matching-overload]
                    torch.tensor([[20, 20, 80, 80]], dtype=torch.float32),
                    format=tv_tensors.BoundingBoxFormat.XYXY,
                    canvas_size=(320, 320),
                ),
            ],
            labels=[
                torch.tensor([0], dtype=torch.long),
                torch.tensor([1, 2], dtype=torch.long),
            ],
            masks=[
                tv_tensors.Mask(torch.zeros((3, 320, 320), dtype=torch.uint8)),
                tv_tensors.Mask(torch.zeros((2, 320, 320), dtype=torch.uint8)),
            ],
            imgs_info=[
                ImageInfo(  # pyrefly: ignore[no-matching-overload]
                    img_idx=0, img_shape=(320, 320), ori_shape=(320, 320)
                ),
                ImageInfo(  # pyrefly: ignore[no-matching-overload]
                    img_idx=1, img_shape=(320, 320), ori_shape=(320, 320)
                ),
            ],
        )

        customized = model._customize_inputs(batch)
        targets = customized["targets"]
        assert len(targets) == 2

        # Every target must have matching boxes/labels/masks counts so the
        # criterion's per-target concatenation does not raise.
        for target in targets:
            n_boxes = target["boxes"].shape[0]
            assert target["labels"].shape[0] == n_boxes
            assert target["masks"].shape[0] == n_boxes

        # Counts are aligned to the per-image minimum (1 for both images here).
        assert targets[0]["boxes"].shape[0] == 1
        assert targets[1]["boxes"].shape[0] == 1

    def test_customize_inputs_rebuilds_boxes_from_masks_on_mismatch(self) -> None:
        """On a boxes/masks mismatch, RF-DETR targets keep box↔mask correspondence.

        The matcher pairs per-target box and mask costs, so after alignment
        ``box[i]`` must be the tight box of ``mask[i]``. Trimming boxes to the
        first ``n`` would pair a box with the wrong mask when a middle instance
        is dropped from only one field, so the boxes are recomputed from masks.
        """
        from torchvision import tv_tensors

        from getitune.data.entity.base import ImageInfo
        from getitune.data.entity.sample import SampleBatch

        model = RFDETRInst(model_name="rfdetr_seg_n", label_info=3)
        size = 320
        # Two masks with distinct rectangles, but only one (unrelated) stored box.
        mask_rects = [(10, 20, 60, 90), (100, 40, 180, 200)]
        mask_data = torch.zeros((2, size, size), dtype=torch.uint8)
        for idx, (x1, y1, x2, y2) in enumerate(mask_rects):
            mask_data[idx, y1:y2, x1:x2] = 1
        batch = SampleBatch(
            images=torch.randn(1, 3, size, size),
            bboxes=[
                tv_tensors.BoundingBoxes(  # pyrefly: ignore[no-matching-overload]
                    torch.tensor([[0, 0, 5, 5]], dtype=torch.float32),
                    format=tv_tensors.BoundingBoxFormat.XYXY,
                    canvas_size=(size, size),
                )
            ],
            labels=[torch.tensor([0], dtype=torch.long)],
            masks=[tv_tensors.Mask(mask_data)],
            imgs_info=[
                ImageInfo(  # pyrefly: ignore[no-matching-overload]
                    img_idx=0, img_shape=(size, size), ori_shape=(size, size)
                )
            ],
        )

        target = model._customize_inputs(batch)["targets"][0]
        # Aligned to the common minimum (1 box vs 2 masks -> 1).
        assert target["boxes"].shape[0] == 1
        assert target["masks"].shape[0] == 1
        # The single kept box must be the (normalized cxcywh) tight box of mask 0,
        # NOT the unrelated stored [0, 0, 5, 5] box.
        x1, y1, x2, y2 = mask_rects[0]
        exp_cxcywh = torch.tensor(
            [
                (x1 + (x2 - 1)) / 2 / size,
                (y1 + (y2 - 1)) / 2 / size,
                (x2 - 1 - x1) / size,
                (y2 - 1 - y1) / size,
            ]
        )
        torch.testing.assert_close(target["boxes"][0].cpu(), exp_cxcywh, rtol=1e-4, atol=1e-4)


class TestEvalTargetShapes:
    """Predictions follow the space ground-truth masks live in, so the metric never compares mismatched sizes."""

    @staticmethod
    def _batch(gt_hw: tuple[int, int] | None) -> object:
        from types import SimpleNamespace

        info = SimpleNamespace(ori_shape=(4000, 6000), img_shape=(640, 640))
        masks = None if gt_hw is None else [torch.zeros((2, *gt_hw), dtype=torch.bool)]
        return SimpleNamespace(imgs_info=[info], masks=masks)

    @pytest.mark.parametrize(
        ("gt_hw", "predicting", "expected"),
        [
            ((640, 640), False, (640, 640)),  # GT resized with the image: stay in input space
            ((4000, 6000), False, (4000, 6000)),  # GT at original size: legacy behaviour
            (None, False, (4000, 6000)),  # no GT
            ((640, 640), True, (4000, 6000)),  # predict always returns original coordinates
        ],
    )
    def test_shapes(self, gt_hw, predicting, expected) -> None:
        from types import SimpleNamespace

        model = SimpleNamespace(trainer=SimpleNamespace(predicting=predicting))
        assert RFDETRMixin._eval_target_shapes(model, self._batch(gt_hw)) == [expected]  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("gt_hw", "predicting", "expected"),
        [
            ((640, 640), False, (640, 640)),
            ((4000, 6000), False, (4000, 6000)),
            ((640, 640), True, (4000, 6000)),
        ],
    )
    def test_shapes_from_polygon_canvas_size(self, gt_hw, predicting, expected) -> None:
        from types import SimpleNamespace

        from getitune.data.entity.polygons import pad_polygons

        info = SimpleNamespace(ori_shape=(4000, 6000), img_shape=(640, 640))
        polys = [
            pad_polygons(
                [torch.tensor([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]], dtype=torch.float32)],
                canvas_size=gt_hw,
            )
        ]
        batch = SimpleNamespace(imgs_info=[info], masks=None, polygons=polys)
        model = SimpleNamespace(trainer=SimpleNamespace(predicting=predicting))
        assert RFDETRMixin._eval_target_shapes(model, batch) == [expected]  # type: ignore[arg-type]

    def test_customize_inputs_skips_mask_materialization_in_eval(self, fxt_instance_seg_batch) -> None:
        from types import SimpleNamespace

        from getitune.data.entity.polygons import pad_polygons

        batch = fxt_instance_seg_batch
        batch.masks = None
        batch.polygons = [
            pad_polygons(
                [
                    torch.tensor([[100.0, 100.0], [300.0, 100.0], [300.0, 300.0], [100.0, 300.0]], dtype=torch.float32),
                    torch.tensor([[200.0, 200.0], [400.0, 200.0], [400.0, 400.0], [200.0, 400.0]], dtype=torch.float32),
                ],
                canvas_size=(640, 640),
            ),
            pad_polygons(
                [torch.tensor([[150.0, 150.0], [350.0, 150.0], [350.0, 350.0], [150.0, 350.0]], dtype=torch.float32)],
                canvas_size=(640, 640),
            ),
        ]
        eval_model = SimpleNamespace(training=False, explain_mode=False, max_total_objects_per_batch=None)
        result = RFDETRMixin._customize_inputs(eval_model, batch)  # type: ignore[arg-type]
        assert batch.masks is None
        assert "masks" not in result["targets"][0]

        train_model = SimpleNamespace(training=True, explain_mode=False, max_total_objects_per_batch=None)
        result_train = RFDETRMixin._customize_inputs(train_model, batch)  # type: ignore[arg-type]
        assert batch.masks is not None
        assert "masks" in result_train["targets"][0]


class TestMaskRCNNEvalMeta:
    """Mask R-CNN style heads render predictions where the GT masks live (no rescale to the original size)."""

    @pytest.mark.parametrize(
        ("gt_hw", "expected_ori", "expected_scale"),
        [
            ((640, 640), (640, 640), (1.0, 1.0)),  # GT resized and padded with the image
            ((4000, 6000), (4000, 6000), (0.1, 0.1)),  # GT at original size: untouched
        ],
    )
    def test_meta(self, gt_hw, expected_ori, expected_scale) -> None:
        from types import SimpleNamespace

        from getitune.backend.lightning.models.instance_segmentation.base import LightningInstanceSegModel

        info = SimpleNamespace(ori_shape=(4000, 6000), img_shape=(640, 640), scale_factor=(0.1, 0.1))
        entity = SimpleNamespace(imgs_info=[info], masks=[torch.zeros((1, *gt_hw), dtype=torch.bool)])

        class _Detached:  # a LightningModule outside of a Trainer raises on ``.trainer``
            @property
            def trainer(self) -> None:
                msg = "not attached to a Trainer"
                raise RuntimeError(msg)

        LightningInstanceSegModel._keep_eval_predictions_in_input_space(_Detached(), entity)  # type: ignore[arg-type]
        assert (info.ori_shape, info.scale_factor) == (expected_ori, expected_scale)
