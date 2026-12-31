# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Tests for getitrack.adapters."""

import importlib.util
from types import SimpleNamespace

import numpy as np
import pytest

from getitrack.adapters import DetectionAdapter, GetiAdapter

_NEEDS_GETITUNE = pytest.mark.skipif(
    importlib.util.find_spec("torch") is None or importlib.util.find_spec("getitune") is None,
    reason="torch and getitune not installed",
)


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="torch not installed")
class TestToDetections:
    """Requires torch; ``to_detections`` converts ``PredictionBatch`` tensors."""

    def _batch(self, n=2) -> SimpleNamespace:
        import torch

        return SimpleNamespace(
            bboxes=[torch.tensor([[10.0, 10.0, 50.0, 50.0], [60.0, 60.0, 90.0, 90.0]][:n])],
            scores=[torch.tensor([0.9, 0.4][:n])],
            labels=[torch.tensor([3, 8][:n])],
        )

    @pytest.mark.parametrize("bf16_field", [None, "bboxes", "scores"])
    def test_converts_tensors(self, bf16_field):
        import torch

        batch = self._batch()
        if bf16_field is not None:
            values = getattr(batch, bf16_field)
            values[0] = values[0].to(torch.bfloat16)

        d = GetiAdapter.to_detections(batch, frame_id=7)
        assert d.frame_id == 7
        assert d.bboxes.dtype == np.float32
        assert d.scores.dtype == np.float32
        assert d.class_ids.dtype == np.int64
        assert d.bboxes.shape == (2, 4)
        assert d.class_ids.tolist() == [3, 8]
        np.testing.assert_array_equal(d.bboxes, batch.bboxes[0].float().numpy())
        np.testing.assert_array_equal(d.scores, batch.scores[0].float().numpy())

    def test_empty_image(self):
        import torch

        batch = SimpleNamespace(
            bboxes=[torch.empty((0, 4))],
            scores=[torch.empty((0,))],
            labels=[torch.empty((0,))],
        )
        d = GetiAdapter.to_detections(batch, frame_id=1)
        assert len(d) == 0

    def test_missing_fields_raise(self):
        batch = SimpleNamespace(bboxes=None, scores=None, labels=None)
        with pytest.raises(ValueError, match="must carry"):
            GetiAdapter.to_detections(batch, frame_id=0)

    def test_image_index_selects_batch_element(self):
        import torch

        batch = SimpleNamespace(
            bboxes=[torch.zeros((1, 4)), torch.tensor([[5.0, 5.0, 9.0, 9.0]])],
            scores=[torch.tensor([0.5]), torch.tensor([0.7])],
            labels=[torch.tensor([0]), torch.tensor([2])],
        )
        d = GetiAdapter.to_detections(batch, frame_id=0, image_index=1)
        assert d.class_ids.tolist() == [2]
        assert d.scores.tolist() == pytest.approx([0.7])


class TestClassNames:
    def test_is_detection_adapter(self):
        assert issubclass(GetiAdapter, DetectionAdapter)

    def test_real_names_become_mapping(self):
        model = SimpleNamespace(label_info=SimpleNamespace(label_names=["person", "car"]))
        assert GetiAdapter(model).class_names == {0: "person", 1: "car"}

    def test_placeholder_names_return_none(self):
        model = SimpleNamespace(label_info=SimpleNamespace(label_names=[f"label_{i}" for i in range(5)]))
        assert GetiAdapter(model).class_names is None

    def test_missing_label_info_returns_none(self):
        assert GetiAdapter(SimpleNamespace()).class_names is None

    def test_empty_names_return_none(self):
        model = SimpleNamespace(label_info=SimpleNamespace(label_names=[]))
        assert GetiAdapter(model).class_names is None


@_NEEDS_GETITUNE
class TestPreprocess:
    """Requires torch + getitune; skipped in getitrack-only environments."""

    def _adapter(
        self, input_size=(64, 96), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0), intensity_config=None
    ) -> GetiAdapter:
        params = SimpleNamespace(input_size=input_size, mean=mean, std=std, intensity_config=intensity_config)
        return GetiAdapter(SimpleNamespace(data_input_params=params))

    def _frame(self, h=480, w=640) -> np.ndarray:
        return np.random.default_rng(0).integers(0, 255, size=(h, w, 3), dtype=np.uint8)

    def test_output_shape_and_scale_factor(self):
        batch = self._adapter(input_size=(64, 96)).preprocess(self._frame(480, 640))
        assert tuple(batch.images.shape) == (1, 3, 64, 96)
        info = batch.imgs_info[0]
        assert info.ori_shape == (480, 640)
        assert info.scale_factor == pytest.approx((64 / 480, 96 / 640))

    def test_unit_range_normalization_for_small_means(self):
        batch = self._adapter(mean=(0.5, 0.5, 0.5), std=(0.5, 0.5, 0.5)).preprocess(self._frame())
        # (x/255 - 0.5) / 0.5 lies in [-1, 1].
        assert float(batch.images.min()) >= -1.0
        assert float(batch.images.max()) <= 1.0

    def test_uint16_scaled_by_intensity_config(self):
        from getitune.config.data import IntensityConfig

        cfg = IntensityConfig(storage_dtype="uint16", max_value=65535.0)
        frame = np.full((10, 10, 3), 30000, dtype=np.uint16)
        batch = self._adapter(input_size=(10, 10), intensity_config=cfg).preprocess(frame)
        # Raw uint16 value scaled by max_value, not 255.
        assert float(batch.images.max()) == pytest.approx(30000 / 65535, abs=1e-4)

    def test_bgr_to_rgb_conversion(self):
        frame = np.zeros((10, 10, 3), dtype=np.uint8)
        frame[:, :, 0] = 255  # blue channel in BGR
        batch = self._adapter(input_size=(10, 10)).preprocess(frame)
        # No intensity config -> uint8 scaling, so blue (255/255) becomes 1.0 in channel 2.
        assert float(batch.images[0, 2].min()) == 1.0
        assert float(batch.images[0, 0].max()) == 0.0


@_NEEDS_GETITUNE
class TestDetect:
    def test_full_round_trip(self):
        class _FakeModel:
            data_input_params = SimpleNamespace(
                input_size=(32, 32), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0), intensity_config=None
            )

            def predict_step(self, batch, batch_idx) -> SimpleNamespace:
                import torch

                assert tuple(batch.images.shape) == (1, 3, 32, 32)
                return SimpleNamespace(
                    bboxes=[torch.tensor([[1.0, 2.0, 3.0, 4.0]])],
                    scores=[torch.tensor([0.9])],
                    labels=[torch.tensor([1])],
                )

        frame = np.zeros((48, 64, 3), dtype=np.uint8)
        d = GetiAdapter(_FakeModel()).detect(frame, frame_id=11)
        assert d.frame_id == 11
        assert len(d) == 1
        assert d.class_ids.tolist() == [1]
