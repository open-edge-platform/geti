# Copyright (C) 2024 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
"""Unit tests for instance segmentation model entity."""

from __future__ import annotations

import numpy as np
import pytest
import torch

from getitune.backend.lightning.models.base import DataInputParams
from getitune.backend.lightning.models.instance_segmentation.base import LightningInstanceSegModel
from getitune.backend.lightning.models.instance_segmentation.maskrcnn_tv import MaskRCNNTV
from getitune.backend.lightning.tools.explain.explain_algo import feature_vector_fn
from getitune.types.export import TaskLevelExportParameters
from getitune.types.label import LabelInfo


class TestLightningInstanceSegModel:
    @pytest.fixture
    def model(self) -> LightningInstanceSegModel:
        return MaskRCNNTV(
            label_info=1,
            model_name="maskrcnn_resnet_50",
            data_input_params=DataInputParams((224, 224), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            pretrained=False,
        )

    def test_get_explain_fn(self, model):
        model.explain_mode = True
        explain_fn = model.get_explain_fn()
        assert callable(explain_fn)

    def test_forward_explain_inst_seg(self, model, fxt_inst_seg_data_entity):
        inputs = fxt_inst_seg_data_entity[2]
        inputs.images = torch.randn(1, 3, 224, 224)
        model.model.feature_vector_fn = feature_vector_fn
        model.model.explain_fn = model.get_explain_fn()
        model.eval()
        result = model._forward_explain_inst_seg(model.model, inputs, mode="predict")

        assert "predictions" in result
        assert "feature_vector" in result
        assert "saliency_map" in result

    def test_customize_inputs(self, model, fxt_inst_seg_data_entity) -> None:
        output_data = model._customize_inputs(fxt_inst_seg_data_entity[2])
        assert output_data["entity"] == fxt_inst_seg_data_entity[2]

    def test_forward_explain(self, model, fxt_inst_seg_data_entity):
        inputs = fxt_inst_seg_data_entity[2]
        inputs.images = [image.float() for image in inputs.images]
        model.training = False
        model.eval()
        model.explain_mode = True
        outputs = model.forward_explain(inputs)

        assert outputs.saliency_map is not None
        assert len(outputs.saliency_map) > 0
        assert outputs.feature_vector is not None
        assert outputs.saliency_map is not None

    def test_reset_restore_model_forward(self, model):
        model.explain_mode = True
        initial_model_forward = model.model.forward

        model._reset_model_forward()
        assert model.original_model_forward is not None
        assert str(model.model.forward) != str(model.original_model_forward)

        model._restore_model_forward()
        assert model.original_model_forward is None
        assert str(model.model.forward) == str(initial_model_forward)

    def test_export_parameters(self, model):
        parameters = model._export_parameters
        assert isinstance(parameters, TaskLevelExportParameters)
        assert parameters.task_type == "instance_segmentation"
        assert parameters.nms_execute is False

    @pytest.mark.parametrize("aliased", [True, False])
    def test_export_parameters_label_info(self, aliased):
        label_names = ["car", "person"]
        label_info = LabelInfo(
            label_names=label_names,
            label_groups=[label_names if aliased else list(label_names)],
            label_ids=["0", "1"],
        )
        model = MaskRCNNTV(
            label_info=label_info,
            model_name="maskrcnn_resnet_50",
            data_input_params=DataInputParams((224, 224), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            pretrained=False,
        )

        exported_label_info = model._export_parameters.label_info

        assert exported_label_info.label_names == ["getitune_empty_lbl", "car", "person"]
        assert exported_label_info.label_ids == ["None", "0", "1"]
        assert exported_label_info.label_groups == [["getitune_empty_lbl", "car", "person"]]
        # Original label info must stay untouched
        assert model.label_info.label_names == ["car", "person"]
        assert model.label_info.label_ids == ["0", "1"]
        assert model.label_info.label_groups == [["car", "person"]]

    def test_export_parameters_to_metadata(self, model):
        # label_info=1 goes through LabelInfo.from_num_classes, where label_groups[0] aliases label_names
        metadata = model._export_parameters.to_metadata()

        assert metadata[("model_info", "labels")] == "getitune_empty_lbl label_0"
        assert metadata[("model_info", "label_ids")] == "None 0"

    def test_export_parameters_with_nms(self, model):
        model.export_nms = True

        parameters = model._export_parameters

        assert parameters.nms_execute is False

    def test_forward_for_tracing_forwards_explain_mode(self, model, mocker):
        observed_arguments = []

        def export_model(_inputs, _meta_info_list, explain_mode=False, with_nms=False) -> tuple[()]:
            observed_arguments.append((explain_mode, with_nms))
            return ()

        mocker.patch.object(model.model, "export", export_model)
        LightningInstanceSegModel.forward_for_tracing(model, torch.randn(1, 3, 224, 224))

        assert observed_arguments == [(False, True)]

    @pytest.mark.parametrize("export_nms", [False, True])
    def test_forward_for_tracing_always_forwards_nms(self, model, mocker, export_nms):
        observed_with_nms = []

        def export_model(_inputs, _meta_info_list, explain_mode=False, with_nms=False) -> tuple[()]:
            observed_with_nms.append(with_nms)
            return ()

        mocker.patch.object(model.model, "export", export_model)
        model.export_nms = export_nms

        LightningInstanceSegModel.forward_for_tracing(model, torch.randn(1, 3, 224, 224))

        assert observed_with_nms == [True]

    def test_export_nms_defaults_to_false(self, model):
        assert model.export_nms is False

    def test_export_nms_can_be_enabled(self):
        model = MaskRCNNTV(
            label_info=1,
            model_name="maskrcnn_resnet_50",
            data_input_params=DataInputParams((224, 224), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            pretrained=False,
            export_nms=True,
        )
        assert model.export_nms is True

    def test_dummy_input(self, model):
        batch_size = 2
        batch = model.get_dummy_input(batch_size)
        assert batch.batch_size == batch_size


def test_filter_outputs_by_threshold_handles_rle_masks():
    """Tiled predictions hold RLE masks (no tensor ``device``); filtering keeps masks aligned with boxes."""
    from types import SimpleNamespace

    from getitune.backend.lightning.models.instance_segmentation.base import LightningInstanceSegModel
    from getitune.data.entity.sample import PredictionBatch
    from getitune.data.utils.structures.mask.mask_util import RLEMasks, crop_to_rle

    shape = (32, 40)
    masks = RLEMasks([crop_to_rle(np.ones((4, 4), dtype=bool), x, 2, shape) for x in (0, 10, 20)], shape)
    outputs = PredictionBatch(
        images=[torch.empty(3, *shape)],
        imgs_info=[None],
        scores=[torch.tensor([0.9, 0.2, 0.7])],
        bboxes=[torch.zeros(3, 4)],  # pyrefly: ignore[bad-argument-type]
        labels=[torch.tensor([0, 1, 2])],
        masks=[masks],  # pyrefly: ignore[bad-argument-type]
    )
    fake_self = SimpleNamespace(best_confidence_threshold=0.5)

    filtered = LightningInstanceSegModel._filter_outputs_by_threshold(
        fake_self,  # pyrefly: ignore[bad-argument-type]
        outputs,  # pyrefly: ignore[bad-argument-type]
    )  # pyrefly: ignore[bad-argument-type]

    assert filtered.labels is not None
    assert filtered.masks is not None
    assert filtered.labels[0].tolist() == [0, 2]
    filtered_masks = filtered.masks[0]
    assert isinstance(filtered_masks, RLEMasks)
    assert filtered_masks.rles == [masks.rles[0], masks.rles[2]]


@pytest.mark.parametrize("use_polygons", [False, True])
@pytest.mark.parametrize("model_cls", [LightningInstanceSegModel, MaskRCNNTV])
def test_customize_inputs_adjusts_eval_space_before_stack_batch(
    model_cls: type[LightningInstanceSegModel],
    use_polygons: bool,
) -> None:
    """Eval-space adjustment must compare against the pre-pad canvas before ``stack_batch`` pads to a 32x multiple."""
    from torchvision import tv_tensors

    from getitune.data.entity.base import ImageInfo
    from getitune.data.entity.polygons import pad_polygons
    from getitune.data.entity.sample import SampleBatch

    target_hw = (650, 650)
    info = ImageInfo.__new__(
        ImageInfo,
        img_idx=0,
        img_shape=target_hw,
        ori_shape=(1000, 1000),
        scale_factor=(0.65, 0.65),
    )
    masks = None if use_polygons else [tv_tensors.Mask(torch.zeros((1, *target_hw), dtype=torch.uint8))]
    polygons = (
        [
            pad_polygons(
                [torch.tensor([[10.0, 10.0], [50.0, 10.0], [50.0, 50.0], [10.0, 50.0]], dtype=torch.float32)],
                canvas_size=target_hw,
            )
        ]
        if use_polygons
        else None
    )
    entity = SampleBatch(
        images=[torch.zeros((3, *target_hw), dtype=torch.float32)],
        imgs_info=[info],
        masks=masks,
        polygons=polygons,
    )

    dummy = object.__new__(model_cls)
    torch.nn.Module.__init__(dummy)
    dummy._trainer = None
    dummy._fabric = None
    dummy.eval()
    result = model_cls._customize_inputs(dummy, entity)

    out_entity = result["entity"]
    assert tuple(out_entity.images.shape[-2:]) == (672, 672)
    assert tuple(out_entity.imgs_info[0].img_shape) == (672, 672)
    assert tuple(out_entity.imgs_info[0].ori_shape) == target_hw
    assert out_entity.imgs_info[0].scale_factor == (1.0, 1.0)
