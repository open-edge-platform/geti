# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from datetime import datetime
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
import pytest
from model_api.adapters import OpenvinoAdapter
from model_api.models import Model
from model_api.tilers import Tiler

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


class TestModelLoader:
    def test_load_returns_handle_with_correct_ids(self, fxt_device_cpu: DeviceInfo, tmp_path: Path) -> None:
        """load() should return a LoadedModelHandle whose IDs match what was passed in."""
        model_id = uuid4()
        variant_id = uuid4()
        fake_model = Mock(spec=Model)
        fake_adapter = Mock(spec=OpenvinoAdapter)

        with (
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
        assert handle.tiler is None
        assert not handle.is_tiled
        assert isinstance(handle.loaded_at, datetime)

    @pytest.mark.parametrize(
        "task_type, tiler_target",
        [
            pytest.param("detection", "model_api.tilers.DetectionTiler", id="detection"),
            pytest.param("instance_segmentation", "model_api.tilers.InstanceSegmentationTiler", id="instance_seg"),
            pytest.param("segmentation", "model_api.tilers.SemanticSegmentationTiler", id="semantic_seg"),
        ],
    )
    def test_load_wraps_tiled_model_in_matching_tiler(
        self, task_type: str, tiler_target: str, fxt_device_cpu: DeviceInfo, tmp_path: Path
    ) -> None:
        """Models with tile_size in IR model_info should be wrapped in the task-appropriate Model API tiler."""
        fake_model = Mock(spec=Model)
        fake_adapter = Mock(spec=OpenvinoAdapter)
        fake_adapter.get_rt_info.return_value.astype.return_value = {
            "task_type": task_type,
            "tile_size": "1280",
            "tiles_overlap": "0.2",
        }
        fake_tiler = Mock(spec=Tiler)

        with (
            patch("model_api.adapters.create_core"),
            patch("model_api.adapters.OpenvinoAdapter", return_value=fake_adapter),
            patch("model_api.models.Model.create_model", return_value=fake_model),
            patch(tiler_target, return_value=fake_tiler) as mock_tiler_cls,
        ):
            handle = ModelLoader.load(
                model_id=uuid4(),
                variant_id=uuid4(),
                model_xml_path=tmp_path / "model.xml",
                device=fxt_device_cpu,
            )

        mock_tiler_cls.assert_called_once_with(
            fake_model,
            configuration={"tile_with_full_img": False},
            execution_mode="async",
        )
        assert handle.model is fake_model
        assert handle.tiler is fake_tiler
        assert handle.is_tiled

    def test_load_respects_explicit_tile_with_full_img_metadata(
        self, fxt_device_cpu: DeviceInfo, tmp_path: Path
    ) -> None:
        """When the IR explicitly sets tile_with_full_img, ModelLoader should not override it."""
        fake_model = Mock(spec=Model)
        fake_adapter = Mock(spec=OpenvinoAdapter)
        fake_adapter.get_rt_info.return_value.astype.return_value = {
            "task_type": "detection",
            "tile_size": "512",
            "tile_with_full_img": "True",
        }
        fake_tiler = Mock(spec=Tiler)

        with (
            patch("model_api.adapters.create_core"),
            patch("model_api.adapters.OpenvinoAdapter", return_value=fake_adapter),
            patch("model_api.models.Model.create_model", return_value=fake_model),
            patch("model_api.tilers.DetectionTiler", return_value=fake_tiler) as mock_tiler_cls,
        ):
            ModelLoader.load(
                model_id=uuid4(),
                variant_id=uuid4(),
                model_xml_path=tmp_path / "model.xml",
                device=fxt_device_cpu,
            )

        mock_tiler_cls.assert_called_once_with(fake_model, configuration={}, execution_mode="async")

    def test_load_ignores_missing_rt_info(self, fxt_device_cpu: DeviceInfo, tmp_path: Path) -> None:
        """Models without model_info RT metadata should load normally without tiling."""
        fake_model = Mock(spec=Model)
        fake_adapter = Mock(spec=OpenvinoAdapter)
        fake_adapter.get_rt_info.side_effect = RuntimeError("Cannot get runtime attribute")

        with (
            patch("model_api.adapters.create_core"),
            patch("model_api.adapters.OpenvinoAdapter", return_value=fake_adapter),
            patch("model_api.models.Model.create_model", return_value=fake_model),
        ):
            handle = ModelLoader.load(
                model_id=uuid4(),
                variant_id=uuid4(),
                model_xml_path=tmp_path / "model.xml",
                device=fxt_device_cpu,
            )

        assert handle.tiler is None
        assert not handle.is_tiled

    def test_handle_infer_batch_uses_tiler_when_present(self, fxt_device_cpu: DeviceInfo) -> None:
        """LoadedModelHandle.infer_batch should call the tiler per image instead of the raw model."""
        fake_model = Mock(spec=Model)
        fake_tiler = Mock(spec=Tiler)
        pred1, pred2 = Mock(), Mock()
        fake_tiler.side_effect = [pred1, pred2]
        handle = LoadedModelHandle(
            model_id=uuid4(),
            variant_id=uuid4(),
            device=fxt_device_cpu,
            model=fake_model,
            loaded_at=datetime.now(),
            tiler=fake_tiler,
        )
        img1 = np.zeros((10, 10, 3), dtype=np.uint8)
        img2 = np.ones((10, 10, 3), dtype=np.uint8)

        results = handle.infer_batch([img1, img2])

        assert results == [pred1, pred2]
        assert fake_tiler.call_count == 2
        fake_model.infer_batch.assert_not_called()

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
