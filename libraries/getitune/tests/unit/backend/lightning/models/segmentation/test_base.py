# Copyright (C) 2023-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
"""Unit tests for segmentation model entity."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import torch
from getidata.fields import TileInfo

from getitune.backend.lightning.models.base import DataInputParams, DefaultOptimizerCallable, DefaultSchedulerCallable
from getitune.backend.lightning.models.segmentation.base import LightningSegmentationModel
from getitune.config.data import TileConfig
from getitune.data.entity.base import BatchLoss
from getitune.data.entity.sample import PredictionBatch, SampleBatch
from getitune.metrics.dice import SegmCallable
from getitune.types.label import SegLabelInfo


class TestLightningSegmentationModel:
    @pytest.fixture
    def model(self, label_info, optimizer, scheduler, metric, torch_compile):
        return LightningSegmentationModel(
            label_info,
            DataInputParams((224, 224), (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            "segm_model",
            optimizer,
            scheduler,
            metric,
            torch_compile,
            pretrained=False,
        )

    @pytest.fixture
    def batch_data_entity(self):
        return SampleBatch(
            images=torch.randn(2, 3, 224, 224),
            imgs_info=[],
            masks=[torch.randn(1, 224, 224), torch.randn(1, 224, 224)],
        )

    @pytest.fixture
    def label_info(self):
        return SegLabelInfo(
            label_names=["Background", "label_0", "label_1"],
            label_groups=[["Background", "label_0", "label_1"]],
            label_ids=["0", "1", "2"],
        )

    @pytest.fixture
    def optimizer(self):
        return DefaultOptimizerCallable

    @pytest.fixture
    def scheduler(self):
        return DefaultSchedulerCallable

    @pytest.fixture
    def metric(self):
        return SegmCallable

    @pytest.fixture
    def torch_compile(self):
        return False

    def test_export_parameters(self, model):
        params = model._export_parameters
        assert params.model_type == "Segmentation"
        assert params.task_type == "segmentation"
        assert params.return_soft_prediction is True
        assert params.soft_threshold == 0.5
        assert params.blur_strength == -1

    @pytest.mark.parametrize(
        ("label_info", "expected_label_info"),
        [
            (
                SegLabelInfo(
                    label_names=["label1", "label2", "label3"],
                    label_groups=[["label1", "label2", "label3"]],
                    label_ids=["0", "1", "2"],
                ),
                SegLabelInfo(
                    label_names=["label1", "label2", "label3"],
                    label_groups=[["label1", "label2", "label3"]],
                    label_ids=["0", "1", "2"],
                ),
            ),
            (SegLabelInfo.from_num_classes(num_classes=5), SegLabelInfo.from_num_classes(num_classes=5)),
        ],
    )
    def test_dispatch_label_info(self, model, label_info, expected_label_info):
        result = model._dispatch_label_info(label_info)
        assert result == expected_label_info

    def test_init(self, model):
        assert model.num_classes == 3
        assert model.model_name == "segm_model"
        assert model.data_input_params.input_size == (224, 224)

    def test_customize_inputs(self, model, batch_data_entity):
        customized_inputs = model._customize_inputs(batch_data_entity)
        assert customized_inputs["inputs"].shape == (2, 3, 224, 224)
        assert customized_inputs["img_metas"] == []
        assert customized_inputs["masks"].shape == (2, 224, 224)

    def test_customize_outputs_training(self, model, batch_data_entity):
        outputs = {"loss": torch.tensor(0.5)}
        customized_outputs = model._customize_outputs(outputs, batch_data_entity)
        assert isinstance(customized_outputs, BatchLoss)
        assert customized_outputs["loss"] == torch.tensor(0.5)

    def test_customize_outputs_predict(self, model, batch_data_entity):
        model.training = False
        outputs = torch.randn(2, 10, 224, 224)
        customized_outputs = model._customize_outputs(outputs, batch_data_entity)
        assert isinstance(customized_outputs, PredictionBatch)
        assert len(customized_outputs.scores) == 0
        assert isinstance(customized_outputs.images, torch.Tensor)
        assert customized_outputs.images.shape == (2, 3, 224, 224)
        assert customized_outputs.imgs_info == []

    def test_dummy_input(self, model: LightningSegmentationModel):
        batch_size = 2
        batch = model.get_dummy_input(batch_size)
        assert batch.batch_size == batch_size


def test_forward_tiles_resizes_every_tile_output_to_its_own_size(mocker) -> None:
    """A batch can hold the whole-image tile (`with_full_img`) next to regular tiles: sizes must not be mixed up."""
    merge_spy = mocker.patch(
        "getitune.backend.lightning.models.segmentation.base.SegmentationTileMerge",
    ).return_value
    merge_spy.merge.return_value = [SimpleNamespace(image=torch.zeros(3, 1, 1), img_info=None, masks=None)]
    # The network output is the same size for every tile, as every tile is resized to the model input size.
    model: Any = SimpleNamespace(
        explain_mode=False,
        num_classes=3,
        tile_config=TileConfig(enable_tiler=True, tile_size=(40, 40), tile_inference_batch_size=2),
        model=lambda **_: torch.rand(2, 3, 16, 16),
        training=False,
        device="cpu",
    )
    model._customize_outputs = lambda outputs, inputs: LightningSegmentationModel._customize_outputs(
        model, outputs, inputs
    )
    tile_infos = [TileInfo(0, 0, 0, 120, 100), TileInfo(0, 0, 0, 40, 40)]
    tile_batch = SimpleNamespace(
        imgs_info=[None],
        unbind=lambda _: [(tile_infos, SampleBatch(images=torch.zeros(2, 3, 16, 16), imgs_info=[None, None]))],
    )

    LightningSegmentationModel.forward_tiles(model, tile_batch)  # pyrefly: ignore[bad-argument-type]

    tile_preds = merge_spy.merge.call_args.args[0]
    assert [tuple(mask.shape) for mask in tile_preds[0].masks] == [(3, 100, 120), (3, 40, 40)]
