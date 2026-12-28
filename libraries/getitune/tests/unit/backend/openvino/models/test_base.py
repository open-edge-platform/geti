# Copyright (C) 2025-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the OpenVINO base model."""

from __future__ import annotations

import inspect
import tempfile
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import numpy as np
import openvino as ov
import openvino.opset13 as opset
import pytest
import torch
from model_api.adapters.inference_adapter import Metadata
from model_api.models import Model
from model_api.models.result import ClassificationResult
from model_api.models.types import NumericalValue

from getitune.backend.openvino import models as ov_models
from getitune.backend.openvino.models import OVModel
from getitune.backend.openvino.models import base as base_module
from getitune.data.entity.sample import SampleBatch
from getitune.types.export import TaskLevelExportParameters
from getitune.types.label import LabelInfo

if TYPE_CHECKING:
    from model_api.adapters import OpenvinoAdapter
    from pytest_mock import MockerFixture


class TestOVModel:
    @pytest.fixture
    def input_batch(self) -> SampleBatch:
        image = [torch.rand(3, 10, 10) for _ in range(3)]
        return SampleBatch(images=torch.stack(image), labels=[])

    @pytest.fixture
    def model(self, get_dummy_ov_cls_model) -> OVModel:
        with tempfile.TemporaryDirectory() as tmp_dir:
            ov.save_model(get_dummy_ov_cls_model, f"{tmp_dir}/model.xml")
            return OVModel(model_path=f"{tmp_dir}/model.xml", model_type="Classification")

    def test_create_model(self, model) -> None:
        pass

    def test_customize_inputs(self, model, input_batch) -> None:
        inputs = model._customize_inputs(input_batch)
        assert isinstance(inputs, dict)
        assert "inputs" in inputs
        assert inputs["inputs"][1].shape == np.transpose(input_batch.images[1].numpy(), (1, 2, 0)).shape

    def test_forward(self, model, input_batch, mocker: MockerFixture) -> None:
        model._customize_outputs = lambda x, _: x
        model.model.postprocess = mocker.Mock(return_value=ClassificationResult())
        outputs = model.forward(input_batch)
        assert isinstance(outputs, list)
        assert len(outputs) == 3
        assert isinstance(outputs[2], ClassificationResult)

    def test_dummy_input(self, model: OVModel):
        batch_size = 2
        batch = model.get_dummy_input(batch_size)
        assert batch.batch_size == batch_size


class TestThroughputHint:
    """The THROUGHPUT hint makes FP16-weight IRs (D-FINE) return random wrong outputs on CPU, so it must stay opt-in."""

    @pytest.mark.parametrize("name", [n for n in ov_models.__all__ if n.startswith("OV")])
    def test_throughput_mode_is_off_by_default(self, name: str) -> None:
        default = inspect.signature(getattr(ov_models, name).__init__).parameters["use_throughput_mode"].default
        assert default is False

    @pytest.mark.parametrize(
        ("use_throughput_mode", "expected"), [(False, {}), (True, {"PERFORMANCE_HINT": "THROUGHPUT"})]
    )
    def test_plugin_config(
        self, get_dummy_ov_cls_model, mocker: MockerFixture, use_throughput_mode: bool, expected: dict
    ) -> None:
        adapter_cls = mocker.spy(base_module, "OpenvinoAdapter")
        with tempfile.TemporaryDirectory() as tmp_dir:
            ov.save_model(get_dummy_ov_cls_model, f"{tmp_dir}/model.xml")
            OVModel(
                model_path=f"{tmp_dir}/model.xml", model_type="Classification", use_throughput_mode=use_throughput_mode
            )

        assert adapter_cls.call_args.kwargs["plugin_config"] == expected


class TestResolveModelType:
    """Tests for OVModel.model_type metadata resolution."""

    @pytest.fixture
    def ov_model_instance(self, get_dummy_ov_cls_model) -> OVModel:
        """Create a minimal OVModel for testing model_type."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            ov.save_model(get_dummy_ov_cls_model, f"{tmp_dir}/model.xml")
            return OVModel(model_path=f"{tmp_dir}/model.xml", model_type="Classification")

    def test_returns_rt_info_model_type_when_present(self, ov_model_instance: OVModel) -> None:
        """When rt_info has model_type, model_type should return it."""
        mock_adapter = MagicMock()
        mock_adapter.model.has_rt_info.return_value = True

        mock_rt_value = MagicMock()
        mock_rt_value.value = "YOLO11"
        mock_adapter.model.get_rt_info.return_value = mock_rt_value

        ov_model_instance._model_adapter = mock_adapter
        result = ov_model_instance.model_type
        assert result == "YOLO11"
        mock_adapter.model.has_rt_info.assert_called_once_with(["model_info", "model_type"])

    def test_returns_class_default_when_no_rt_info(self, ov_model_instance: OVModel) -> None:
        """When rt_info has no model_type, should fall back to constructor default."""
        mock_adapter = MagicMock()
        mock_adapter.model.has_rt_info.return_value = False

        ov_model_instance._model_adapter = mock_adapter
        result = ov_model_instance.model_type
        assert result == "Classification"

    def test_returns_class_default_when_rt_info_empty(self, ov_model_instance: OVModel) -> None:
        """When rt_info model_type is empty string, should fall back to constructor default."""
        mock_adapter = MagicMock()
        mock_adapter.model.has_rt_info.return_value = True

        mock_rt_value = MagicMock()
        mock_rt_value.value = ""
        mock_adapter.model.get_rt_info.return_value = mock_rt_value

        ov_model_instance._model_adapter = mock_adapter
        result = ov_model_instance.model_type
        assert result == "Classification"

    def test_returns_same_type_without_logging_when_matching(self, ov_model_instance: OVModel) -> None:
        """When rt_info model_type matches class default, should return it without override log."""
        mock_adapter = MagicMock()
        mock_adapter.model.has_rt_info.return_value = True

        mock_rt_value = MagicMock()
        mock_rt_value.value = "Classification"
        mock_adapter.model.get_rt_info.return_value = mock_rt_value

        ov_model_instance._model_adapter = mock_adapter
        result = ov_model_instance.model_type
        assert result == "Classification"

    def test_ssd_default_overridden_by_yolo11(self) -> None:
        """Simulates the OVDetectionModel case: default 'SSD' overridden by 'YOLO11' from rt_info."""
        ov_model = object.__new__(OVModel)
        ov_model._model_type = "SSD"
        ov_model.model_path = "model.xml"

        mock_adapter = MagicMock()
        mock_adapter.model.has_rt_info.return_value = True

        mock_rt_value = MagicMock()
        mock_rt_value.value = "YOLO11"
        mock_adapter.model.get_rt_info.return_value = mock_rt_value

        ov_model._model_adapter = mock_adapter
        result = ov_model.model_type
        assert result == "YOLO11"


class TestMapCompiledOutputKeys:
    """Tests for mapping externally compiled model outputs to ModelAPI output keys."""

    @staticmethod
    def _wrapper(outputs: dict) -> MagicMock:
        model = MagicMock()
        model.outputs = outputs
        return model

    @staticmethod
    def _compiled(names: list[set[str]]) -> MagicMock:
        compiled_model = MagicMock()
        compiled_model.outputs = []
        for output_names in names:
            output = MagicMock()
            output.get_names.return_value = output_names
            compiled_model.outputs.append(output)
        return compiled_model

    def test_maps_named_outputs_by_name(self) -> None:
        wrapper = self._wrapper(
            {"boxes": Metadata(names={"boxes"}), "labels": Metadata(names={"labels"})},
        )
        # NNCF may return the outputs in a different order than the wrapper.
        compiled_model = self._compiled([{"labels"}, {"boxes"}])

        assert OVModel._map_compiled_output_keys(wrapper, compiled_model) == ["labels", "boxes"]

    def test_maps_unnamed_outputs_positionally(self) -> None:
        """Ultralytics YOLO-seg exports have unnamed output tensors, keyed by port object."""
        det_port, proto_port = object(), object()
        wrapper = self._wrapper({det_port: Metadata(names=set()), proto_port: Metadata(names=set())})
        compiled_model = self._compiled([set(), set()])

        assert OVModel._map_compiled_output_keys(wrapper, compiled_model) == [det_port, proto_port]

    def test_maps_unknown_names_positionally(self) -> None:
        wrapper = self._wrapper({"boxes": Metadata(names={"boxes"}), "labels": Metadata(names={"labels"})})
        compiled_model = self._compiled([{"renamed_by_nncf"}, {"labels"}])

        assert OVModel._map_compiled_output_keys(wrapper, compiled_model) == ["boxes", "labels"]


class TestSelectPrimaryMetric:
    """Tests for choosing the accuracy indicator of accuracy-aware quantization."""

    def test_returns_first_scalar_tensor(self) -> None:
        results = {"map": torch.tensor(0.75), "map_50": torch.tensor(0.9)}

        assert OVModel._select_primary_metric(results) == pytest.approx(0.75)

    def test_returns_plain_number(self) -> None:
        assert OVModel._select_primary_metric({"Dice": 0.5}) == pytest.approx(0.5)

    def test_skips_leading_non_scalar_entries(self) -> None:
        """The multi-label classification metric emits confusion matrices first."""
        results = {
            "conf_matrix": [torch.zeros(2, 2), torch.zeros(2, 2)],
            "accuracy": torch.tensor(0.8),
            "map": torch.tensor(0.6),
        }

        assert OVModel._select_primary_metric(results) == pytest.approx(0.8)

    def test_skips_multi_element_tensors(self) -> None:
        results = {"map_per_class": torch.tensor([0.1, 0.2]), "accuracy": torch.tensor(0.4)}

        assert OVModel._select_primary_metric(results) == pytest.approx(0.4)

    def test_raises_when_no_scalar_metric(self) -> None:
        with pytest.raises(RuntimeError, match="No scalar metric"):
            OVModel._select_primary_metric({"conf_matrix": [torch.zeros(2, 2)]})


class TestLetterboxPad:
    """Tiles reach Model API already scaled to [0, 1], so the letterbox pad (114 in uint8) must be scaled as well."""

    @staticmethod
    def _save_letterbox_ir(path: str, model_info: dict[str, str | None]) -> None:
        param_node = ov.op.Parameter(ov.Type.f32, ov.Shape([1, 3, 64, 64]))
        # Classification needs a [1, C, 1, 1] output; the spatial mean still shows the pad, see the test below.
        spatial_mean = opset.reduce_mean(param_node, opset.constant([2, 3], dtype=np.int32), keep_dims=True)
        # The openvino stubs reject Node results, although the runtime accepts them (see the dummy model in conftest).
        ov_model = ov.Model(spatial_mean, [param_node])  # pyrefly: ignore[no-matching-overload]
        ov_model.outputs[0].tensor.set_names({"output"})
        export_params = TaskLevelExportParameters(
            model_type="Classification",
            model_name="dummy_model",
            task_type="classification",
            multilabel=True,
            label_info=LabelInfo(["car", "truck"], ["0", "1"], [["car"], ["truck"]]),
            optimization_config={},
        )
        for key, data in export_params.to_metadata().items():
            ov_model.set_rt_info(data, list(key))
        for key, value in {"resize_type": "fit_to_window_letterbox", "pad_value": "114", **model_info}.items():
            if value is not None:  # None drops a default key
                ov_model.set_rt_info(value, ["model_info", key])
        ov.save_model(ov_model, path)

    @pytest.mark.parametrize(
        ("model_info", "expected_pad"),
        [
            # Same as the training Resize: x / 255 for any float image, whatever the IR input dtype is.
            ({"input_dtype": "u8", "intensity_mode": "scale_to_unit"}, 114 / 255),
            ({"input_dtype": "u16", "intensity_mode": "scale_to_unit"}, 114 / 255),
            ({}, 114 / 255),
            ({"pad_value": "0"}, 0.0),
        ],
    )
    def test_pad_is_scaled_like_training_resize(self, model_info: dict, expected_pad: float) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._save_letterbox_ir(f"{tmp_dir}/model.xml", model_info)
            model = OVModel(model_path=f"{tmp_dir}/model.xml", model_type="Classification")

        # The property keeps the original units: the engine passes it to the training Resize, which scales it itself.
        assert model.pad_value == int(float(model_info.get("pad_value", 114)))

        # A narrow 64x16 float tile of 0.5 fills the model height, so letterbox pads 48 of the 64 columns.
        tile = np.full((1, 64, 16, 3), 0.5, dtype=np.float32)
        adapter = cast("OpenvinoAdapter", model.model.inference_adapter)
        mean = ov.Core().compile_model(adapter.model, "CPU")(tile)[0]

        pad = (mean * 64 - 16 * 0.5) / 48  # mean = (16 * 0.5 + 48 * pad) / 64
        np.testing.assert_allclose(pad, expected_pad, atol=1e-4)  # float32 mean

    def test_pad_stays_in_uint8_units_for_raw_uint8_input(self) -> None:
        config = {"input_dtype": "u8", "intensity_mode": "scale_to_unit"}
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._save_letterbox_ir(f"{tmp_dir}/model.xml", {})
            model = OVModel(
                model_path=f"{tmp_dir}/model.xml", model_type="Classification", model_api_configuration=config
            )

        assert cast("Any", model.model).params.pad_value == 114

    def test_pad_defaults_to_wrapper_default_without_metadata(self, mocker: MockerFixture) -> None:
        wrapper = Model.get_model_class("Classification")
        parameters = wrapper.parameters()
        parameters["pad_value"] = NumericalValue(float, default_value=114, min=0, max=65535)
        mocker.patch.object(wrapper, "parameters", return_value=parameters)
        with tempfile.TemporaryDirectory() as tmp_dir:
            self._save_letterbox_ir(f"{tmp_dir}/model.xml", {"pad_value": None})
            model = OVModel(model_path=f"{tmp_dir}/model.xml", model_type="Classification")

        assert model.pad_value == 114
