# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from datetime import datetime
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from model_api.adapters import OpenvinoAdapter
from model_api.models import DetectionModel, InstanceSegmentationModel, Model, SegmentationModel

from app.models.system import DeviceInfo, DeviceType
from app.services.inference.model_loader import MODELAPI_NSTREAMS, LoadedModelHandle, ModelLoader


@pytest.fixture
def fxt_device_cpu() -> DeviceInfo:
    return DeviceInfo(type=DeviceType.CPU, name="cpu")


@pytest.fixture
def fxt_loaded_handle(fxt_device_cpu: DeviceInfo) -> LoadedModelHandle:
    fake_model = Mock(spec=Model)
    fake_model.inference_adapter = Mock(spec=OpenvinoAdapter)
    return LoadedModelHandle(
        model_id=uuid4(),
        variant_id=uuid4(),
        device=fxt_device_cpu,
        model=fake_model,
        loaded_at=datetime.now(),
    )


def _tiled_model(model_cls: type, model_info: dict) -> Mock:
    model = Mock(spec=model_cls)
    model.inference_adapter = Mock(spec=OpenvinoAdapter)
    model.inference_adapter.get_rt_info.return_value.astype.return_value = model_info
    return model


class TestModelLoaderTiler:
    def test_no_tiler_without_tile_settings(self) -> None:
        model = _tiled_model(DetectionModel, {"confidence_threshold": "0.5"})

        assert ModelLoader._create_tiler(model) is None

    def test_no_tiler_without_model_info(self) -> None:
        model = Mock(spec=DetectionModel)
        model.inference_adapter = Mock(spec=OpenvinoAdapter)
        model.inference_adapter.get_rt_info.side_effect = RuntimeError("Cannot get runtime attribute")

        assert ModelLoader._create_tiler(model) is None

    @pytest.mark.parametrize(
        ("model_cls", "tiler_name"),
        [
            (DetectionModel, "DetectionTiler"),
            (InstanceSegmentationModel, "InstanceSegmentationTiler"),
            (SegmentationModel, "SemanticSegmentationTiler"),
        ],
    )
    def test_tiler_matches_model_task_and_runs_in_async_mode(self, model_cls: type, tiler_name: str) -> None:
        model = _tiled_model(model_cls, {"tile_size": "400", "tile_with_full_img": "True", "tile_iou_threshold": "0.3"})

        with patch(f"model_api.tilers.{tiler_name}") as tiler_cls:
            tiler = ModelLoader._create_tiler(model)

        assert tiler is tiler_cls.return_value
        # The IR values are kept: nothing overrides a setting the IR has.
        tiler_cls.assert_called_once_with(model, {}, execution_mode="async")

    def test_ir_without_the_merge_settings_gets_the_values_it_was_evaluated_with(self) -> None:
        """Older IRs were trained on tiles only and evaluated with the default merge IoU, not Model API's."""
        model = _tiled_model(DetectionModel, {"tile_size": "400", "iou_threshold": "0.8"})

        with patch("model_api.tilers.DetectionTiler") as tiler_cls:
            ModelLoader._create_tiler(model)

        expected = {"tile_with_full_img": False, "tile_iou_threshold": 0.45}
        tiler_cls.assert_called_once_with(model, expected, execution_mode="async")

    def test_ir_with_one_merge_setting_only_gets_the_missing_one(self) -> None:
        model = _tiled_model(DetectionModel, {"tile_size": "400", "tile_iou_threshold": "0.3"})

        with patch("model_api.tilers.DetectionTiler") as tiler_cls:
            ModelLoader._create_tiler(model)

        tiler_cls.assert_called_once_with(model, {"tile_with_full_img": False}, execution_mode="async")

    def test_unsupported_model_type_is_not_tiled(self) -> None:
        model = _tiled_model(Model, {"tile_size": "400"})

        assert ModelLoader._create_tiler(model) is None


class TestLoadedModelHandleInferBatch:
    def test_plain_model_uses_batch_inference(self, fxt_loaded_handle: LoadedModelHandle) -> None:
        images = [Mock(), Mock()]
        infer_batch = cast(Mock, fxt_loaded_handle.model.infer_batch)

        result = fxt_loaded_handle.infer_batch(images)

        assert result is infer_batch.return_value
        infer_batch.assert_called_once_with(images)

    def test_tiled_model_runs_the_tiler_on_each_image(self, fxt_loaded_handle: LoadedModelHandle) -> None:
        tiler = Mock(side_effect=["first", "second"])
        handle = LoadedModelHandle(
            model_id=fxt_loaded_handle.model_id,
            variant_id=fxt_loaded_handle.variant_id,
            device=fxt_loaded_handle.device,
            model=fxt_loaded_handle.model,
            loaded_at=fxt_loaded_handle.loaded_at,
            tiler=tiler,
        )
        images = [Mock(), Mock()]

        assert handle.infer_batch(images) == ["first", "second"]
        cast(Mock, fxt_loaded_handle.model.infer_batch).assert_not_called()


class TestModelLoader:
    def test_load_returns_handle_with_correct_ids(self, fxt_device_cpu: DeviceInfo, tmp_path: Path) -> None:
        """load() should return a LoadedModelHandle whose IDs match what was passed in."""
        model_id = uuid4()
        variant_id = uuid4()
        fake_model = Mock(spec=Model)
        fake_adapter = Mock(spec=OpenvinoAdapter)

        with (
            patch.object(ModelLoader, "_create_tiler", return_value=None),
            patch("model_api.adapters.create_core") as mock_create_core,
            patch("model_api.adapters.OpenvinoAdapter", return_value=fake_adapter) as mock_adapter_cls,
            patch("model_api.models.Model.create_model", return_value=fake_model) as mock_create_model,
        ):
            handle = ModelLoader.load(
                model_id=model_id,
                variant_id=variant_id,
                model_xml_path=tmp_path / "model.xml",
                device=fxt_device_cpu,
            )

            mock_adapter_cls.assert_called_once_with(
                mock_create_core.return_value,
                str(tmp_path / "model.xml"),
                device="CPU",
                max_num_requests=int(MODELAPI_NSTREAMS),
            )
            mock_create_model.assert_called_once_with(fake_adapter)

        assert handle.model_id == model_id
        assert handle.variant_id == variant_id
        assert handle.device == fxt_device_cpu
        assert handle.model is fake_model
        assert isinstance(handle.loaded_at, datetime)

    def test_unload_deletes_async_queue_and_compiled_model(self, fxt_loaded_handle: LoadedModelHandle) -> None:
        """unload() should delete both async_queue and compiled_model from the adapter."""
        adapter = cast(OpenvinoAdapter, fxt_loaded_handle.model.inference_adapter)
        async_queue = Mock()
        adapter.async_queue = async_queue
        adapter.compiled_model = Mock()

        ModelLoader.unload(fxt_loaded_handle)

        # In-flight requests must be drained before deleting the queue to avoid a GIL deadlock.
        async_queue.wait_all.assert_called_once_with()
        assert not hasattr(adapter, "async_queue")
        assert not hasattr(adapter, "compiled_model")

    def test_unload_still_releases_resources_if_drain_fails(self, fxt_loaded_handle: LoadedModelHandle) -> None:
        """If draining in-flight requests raises, unload() must still release the native resources."""
        adapter = cast(OpenvinoAdapter, fxt_loaded_handle.model.inference_adapter)
        async_queue = Mock()
        async_queue.wait_all.side_effect = RuntimeError("boom")
        adapter.async_queue = async_queue
        adapter.compiled_model = Mock()

        ModelLoader.unload(fxt_loaded_handle)

        async_queue.wait_all.assert_called_once_with()
        assert not hasattr(adapter, "async_queue")
        assert not hasattr(adapter, "compiled_model")
