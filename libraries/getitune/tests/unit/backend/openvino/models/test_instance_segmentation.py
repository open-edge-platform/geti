# Copyright (C) 2025-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for OVInstanceSegmentationModel tiled inference (forward_tiles delegation)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import torch
from model_api.models.result import InstanceSegmentationResult
from torchvision import tv_tensors

from getitune.backend.openvino.models.instance_segmentation import OVInstanceSegmentationModel
from getitune.config.data import TileConfig
from getitune.data.entity.base import ImageInfo
from getitune.data.entity.sample import PredictionBatch, SampleBatch
from getitune.data.entity.tile import TileBatchData
from getitune.data.utils.structures.mask.mask_util import RLEMasks, encode_rle


class _FakeInstanceSegResult:
    """Mimics model_api InstanceSegmentationResult with numpy arrays."""

    def __init__(self, bboxes: np.ndarray, scores: np.ndarray, labels: np.ndarray, masks: np.ndarray):
        self.bboxes = bboxes
        self.scores = scores
        self.labels = labels
        self.masks = masks
        self.saliency_map = []
        self.feature_vector = np.ndarray(0)


class _FakeTileInfo:
    """Minimal datumaro-TileInfo stand-in exposing tile placement fields."""

    def __init__(self, x: int, y: int, width: int, height: int, source_sample_idx: int = 0):
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.source_sample_idx = source_sample_idx


class _FakeTileBatchInstSeg(TileBatchData):
    """Minimal TileBatchData subclass exposing the fields forward_tiles reads."""

    def __init__(self, imgs_info, batch_tiles, batch_tile_tile_infos):
        self.imgs_info = imgs_info
        self.batch_tiles = batch_tiles
        self.batch_tile_tile_infos = batch_tile_tile_infos


class TestOVInstanceSegmentationModelTiling:
    """Tests for tile-aware inference in OVInstanceSegmentationModel (forward_tiles delegation)."""

    @pytest.fixture
    def inst_seg_model(self):
        with patch.object(OVInstanceSegmentationModel, "__init__", lambda *_args, **_kwargs: None):
            model = OVInstanceSegmentationModel.__new__(OVInstanceSegmentationModel)
            model.model = MagicMock()
            model.tile_config = TileConfig(enable_tiler=True, tile_size=(200, 200))
            model._label_info = MagicMock()
            model._label_info.num_classes = 3
            model.hparams = {}
            return model

    def _make_tile_batch(self) -> _FakeTileBatchInstSeg:
        ori_info = ImageInfo(  # pyrefly: ignore[no-matching-overload]
            img_idx=0,
            img_shape=(256, 256),
            ori_shape=(256, 256),
        )
        batch_tiles = [[torch.rand(3, 200, 200), torch.rand(3, 200, 200)]]
        tile_infos = [
            _FakeTileInfo(x=0, y=0, width=200, height=200),
            _FakeTileInfo(x=56, y=56, width=200, height=200),
        ]
        return _FakeTileBatchInstSeg(
            imgs_info=[ori_info],
            batch_tiles=batch_tiles,
            batch_tile_tile_infos=[tile_infos],
        )

    def test_forward_tiles_delegates_to_model_api_tiler(self, inst_seg_model):
        """forward_tiles feeds native tiles + coords to the ModelAPI tiler and converts the merged result."""
        tile_batch = self._make_tile_batch()

        merged = _FakeInstanceSegResult(
            bboxes=np.array([[10, 10, 50, 50]], dtype=np.int32),
            scores=np.array([0.9], dtype=np.float32),
            labels=np.array([2], dtype=np.int32),  # 1-based ModelAPI label -> getitune label 1
            masks=np.ones((1, 256, 256), dtype=np.uint8),
        )
        tiler = MagicMock()
        tiler.predict_tiles.return_value = merged
        inst_seg_model._get_tiler = MagicMock(return_value=tiler)

        result = inst_seg_model.forward_tiles(tile_batch)

        tiler.predict_tiles.assert_called_once()
        call_tiles, call_coords, call_shape = tiler.predict_tiles.call_args.args
        assert len(call_tiles) == 2
        assert call_tiles[0].shape == (200, 200, 3)
        assert call_coords == [[0, 0, 200, 200], [56, 56, 256, 256]]
        assert call_shape == (256, 256, 3)

        assert isinstance(result, PredictionBatch)
        assert result.bboxes is not None
        assert result.scores is not None
        assert result.labels is not None
        torch.testing.assert_close(
            result.bboxes[0].data,
            torch.tensor([[10.0, 10.0, 50.0, 50.0]]),
        )
        torch.testing.assert_close(result.scores[0], torch.tensor([0.9]))
        # ModelAPI 1-based label shifted down to getitune 0-based.
        torch.testing.assert_close(result.labels[0], torch.tensor([1]))
        assert result.masks is not None
        assert result.masks[0].shape == (1, 256, 256)

    def test_forward_tiles_crops_become_rle_without_dense_masks(self, inst_seg_model, monkeypatch):
        """Large merged results go straight to RLE, equal to the dense result, and `.masks` is never read."""
        monkeypatch.setattr("getitune.backend.openvino.models.instance_segmentation.MAX_DENSE_MASK_BYTES", 1)
        tile_batch = self._make_tile_batch()
        crop = np.ones((10, 20), dtype=np.uint8)
        merged = MagicMock()
        merged.bboxes = np.array([[10, 10, 30, 20]], dtype=np.int32)
        merged.scores = np.array([0.9], dtype=np.float32)
        merged.labels = np.array([2], dtype=np.int32)
        merged.mask_crops = [(crop, 10, 10)]
        type(merged).masks = property(lambda _: pytest.fail("dense masks were built"))
        tiler = MagicMock()
        tiler.predict_tiles.return_value = merged
        inst_seg_model._get_tiler = MagicMock(return_value=tiler)

        result = inst_seg_model.forward_tiles(tile_batch)

        assert result.masks is not None
        assert isinstance(result.masks[0], RLEMasks)
        dense = torch.zeros((256, 256), dtype=torch.uint8)
        dense[10:20, 10:30] = 1
        assert result.masks[0].rles == [encode_rle(dense.bool())]

    def test_small_merged_results_stay_dense(self, inst_seg_model):
        """Below the dense-size limit, tiled predictions keep tensor masks, as before."""
        merged = MagicMock()
        merged.bboxes = np.array([[10, 10, 30, 20]], dtype=np.int32)
        merged.scores = np.array([0.9], dtype=np.float32)
        merged.labels = np.array([2], dtype=np.int32)
        merged.mask_crops = [(np.ones((10, 20), dtype=np.uint8), 10, 10)]
        merged.masks = np.zeros((1, 256, 256), dtype=np.uint8)
        tiler = MagicMock()
        tiler.predict_tiles.return_value = merged
        inst_seg_model._get_tiler = MagicMock(return_value=tiler)

        result = inst_seg_model.forward_tiles(self._make_tile_batch())

        assert result.masks is not None
        assert isinstance(result.masks[0], torch.Tensor)
        assert result.masks[0].shape == (1, 256, 256)

    def test_predict_step_filters_rle_masks_by_confidence(self, inst_seg_model, monkeypatch):
        """Tiled predictions carry RLE masks; the confidence filter must keep them aligned with boxes."""
        monkeypatch.setattr("getitune.backend.openvino.models.instance_segmentation.MAX_DENSE_MASK_BYTES", 1)
        inst_seg_model.hparams = {"best_confidence_threshold": 0.5}
        merged = MagicMock()
        merged.bboxes = np.array([[10, 10, 30, 20], [50, 50, 70, 60]], dtype=np.int32)
        merged.scores = np.array([0.9, 0.2], dtype=np.float32)
        merged.labels = np.array([2, 2], dtype=np.int32)
        merged.mask_crops = [(np.ones((10, 20), dtype=np.uint8), 10, 10), (np.ones((10, 20), dtype=np.uint8), 50, 50)]
        tiler = MagicMock()
        tiler.predict_tiles.return_value = merged
        inst_seg_model._get_tiler = MagicMock(return_value=tiler)

        result = inst_seg_model.predict_step(self._make_tile_batch())

        assert result.scores is not None
        assert result.masks is not None
        assert result.scores[0].tolist() == pytest.approx([0.9])
        masks = result.masks[0]
        assert isinstance(masks, RLEMasks)
        assert len(masks) == 1
        dense = torch.zeros((256, 256), dtype=torch.bool)
        dense[10:20, 10:30] = True
        assert masks.rles == [encode_rle(dense)]

    def test_forward_tiles_empty_masks_yield_none(self, inst_seg_model):
        """When no instances survive merging, masks must be reported as None."""
        tile_batch = self._make_tile_batch()
        merged = _FakeInstanceSegResult(
            bboxes=np.empty((0, 4), dtype=np.int32),
            scores=np.empty((0,), dtype=np.float32),
            labels=np.empty((0,), dtype=np.int32),
            masks=np.empty((0, 256, 256), dtype=np.uint8),
        )
        tiler = MagicMock()
        tiler.predict_tiles.return_value = merged
        inst_seg_model._get_tiler = MagicMock(return_value=tiler)

        result = inst_seg_model.forward_tiles(tile_batch)
        assert result.masks is None
        assert result.bboxes is not None
        assert result.bboxes[0].shape == (0, 4)

    def test_get_tiler_reuses_existing_model_api_tiler(self, inst_seg_model):
        """_get_tiler returns the already-wrapped ModelAPI tiler without constructing a new one."""
        from model_api.tilers import InstanceSegmentationTiler

        existing = InstanceSegmentationTiler.__new__(InstanceSegmentationTiler)
        inst_seg_model.model = existing
        assert inst_seg_model._get_tiler() is existing

    def test_get_tiler_merges_with_tile_config_not_ir_settings(self, inst_seg_model):
        """Cross-tile merge settings come from tile_config, not from the IR the tiler was built from."""
        from model_api.tilers import InstanceSegmentationTiler

        existing = MagicMock(spec=InstanceSegmentationTiler, iou_threshold=0.8, max_pred_number=100)
        inst_seg_model.model = existing
        inst_seg_model.tile_config = TileConfig(
            enable_tiler=True, iou_threshold=0.37, max_num_instances=37, with_full_img=True
        )

        assert inst_seg_model._get_tiler() is existing
        assert existing.tile_iou_threshold == 0.37
        assert existing.tile_with_full_img is True
        assert existing.max_pred_number == 37

    def test_get_tiler_updates_cached_fallback_tiler(self, inst_seg_model):
        """A fallback tiler cached under an earlier tile_config follows later tile_config changes."""
        from model_api.tilers import InstanceSegmentationTiler

        fallback = MagicMock(spec=InstanceSegmentationTiler, iou_threshold=0.45, max_pred_number=1500)
        inst_seg_model._fallback_tiler = fallback
        inst_seg_model.tile_config = TileConfig(enable_tiler=True, iou_threshold=0.4, max_num_instances=500)

        assert inst_seg_model._get_tiler() is fallback
        assert fallback.tile_iou_threshold == 0.4
        assert fallback.max_pred_number == 500

    def test_get_tiler_keeps_ir_settings_when_tiling_is_disabled(self, inst_seg_model):
        from model_api.tilers import InstanceSegmentationTiler

        existing = MagicMock(spec=InstanceSegmentationTiler, iou_threshold=0.8, max_pred_number=100)
        inst_seg_model.model = existing
        inst_seg_model.tile_config = TileConfig(enable_tiler=False, iou_threshold=0.37)

        inst_seg_model._get_tiler()

        assert existing.iou_threshold == 0.8
        assert existing.max_pred_number == 100


class TestInputSpaceEvaluation:
    """Predictions stay in input space only during test_step, never in predict."""

    def _run(self, evaluating: bool) -> PredictionBatch:
        with patch.object(OVInstanceSegmentationModel, "__init__", lambda *_a, **_k: None):
            model = OVInstanceSegmentationModel.__new__(OVInstanceSegmentationModel)
        model._evaluating = evaluating
        info = ImageInfo.__new__(
            ImageInfo, img_idx=0, img_shape=(64, 64), ori_shape=(128, 128), scale_factor=(0.5, 0.5)
        )
        output = InstanceSegmentationResult(
            bboxes=np.array([[8, 8, 32, 32]], dtype=np.int32),
            labels=np.array([1], dtype=np.int32),
            masks=np.ones((1, 64, 64), dtype=np.uint8),
            scores=np.array([0.9], dtype=np.float32),
        )
        # ground truth masks already resized to the model input
        gt: Any = [torch.zeros(1, 64, 64)]
        inputs = SampleBatch(images=[torch.zeros(3, 64, 64)], imgs_info=[info], masks=gt)
        return model._customize_outputs([output], inputs)

    def test_evaluation_keeps_input_space(self):
        preds = self._run(evaluating=True)
        assert preds.bboxes is not None
        assert preds.bboxes[0].canvas_size == (64, 64)

    def test_predict_returns_original_space(self):
        preds = self._run(evaluating=False)
        assert preds.bboxes is not None
        assert preds.bboxes[0].canvas_size == (128, 128)

    def test_evaluation_keeps_input_space_for_polygons(self):
        from getitune.data.entity.polygons import polygons_from_object_array

        with patch.object(OVInstanceSegmentationModel, "__init__", lambda *_a, **_k: None):
            model = OVInstanceSegmentationModel.__new__(OVInstanceSegmentationModel)
        model._evaluating = True
        info = ImageInfo.__new__(
            ImageInfo, img_idx=0, img_shape=(64, 64), ori_shape=(128, 128), scale_factor=(0.5, 0.5)
        )
        output = InstanceSegmentationResult(
            bboxes=np.array([[8, 8, 32, 32]], dtype=np.int32),
            labels=np.array([1], dtype=np.int32),
            masks=np.ones((1, 64, 64), dtype=np.uint8),
            scores=np.array([0.9], dtype=np.float32),
        )
        poly = polygons_from_object_array(
            [np.array([[8.0, 8.0], [32.0, 8.0], [32.0, 32.0], [8.0, 32.0]], dtype=np.float32)],
            (64, 64),
        )
        inputs = SampleBatch(images=[torch.zeros(3, 64, 64)], imgs_info=[info], polygons=[poly])
        preds = model._customize_outputs([output], inputs)
        assert preds.bboxes is not None
        assert preds.bboxes[0].canvas_size == (64, 64)

    def test_prepare_metric_inputs_accepts_polygons_without_masks(self):
        from getitune.data.entity.polygons import polygons_from_object_array

        with patch.object(OVInstanceSegmentationModel, "__init__", lambda *_a, **_k: None):
            model = OVInstanceSegmentationModel.__new__(OVInstanceSegmentationModel)
        info = ImageInfo.__new__(ImageInfo, img_idx=0, img_shape=(64, 64), ori_shape=(64, 64))
        poly = polygons_from_object_array(
            [np.array([[8.0, 8.0], [32.0, 8.0], [32.0, 32.0], [8.0, 32.0]], dtype=np.float32)],
            (64, 64),
        )
        boxes: Any = [torch.tensor([[8.0, 8.0, 32.0, 32.0]])]
        inputs = SampleBatch(
            images=[torch.zeros(3, 64, 64)],
            imgs_info=[info],
            bboxes=boxes,
            labels=[torch.tensor([0])],
            polygons=[poly],
        )
        preds = PredictionBatch(
            images=[torch.zeros(3, 64, 64)],
            imgs_info=[info],
            bboxes=boxes,
            labels=[torch.tensor([0])],
            scores=[torch.tensor([0.9])],
            masks=[tv_tensors.Mask(torch.ones((1, 64, 64), dtype=torch.uint8))],
        )
        metric_inputs = model.prepare_metric_inputs(preds, inputs)
        assert isinstance(metric_inputs, dict)
        assert len(metric_inputs["target"]) == 1
        assert len(metric_inputs["target"][0]["masks"]) == 1
