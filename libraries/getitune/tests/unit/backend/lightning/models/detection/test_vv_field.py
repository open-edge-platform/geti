"""Tests for the VV Field detection integration."""

import hashlib
import json
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
import torch
from torchvision import tv_tensors

from getitune.backend.lightning.models.base import DataInputParams
from getitune.backend.lightning.models.detection.detectors.vv_field_network import (
    FieldV04,
    FieldWide,
    field_loss,
    field_targets,
    field_v04_decode,
    field_v04_loss,
    field_v04_targets,
    field_v04_valid_sizes,
)
from getitune.backend.lightning.models.detection.vv_field import VVField
from getitune.data.entity.base import ImageInfo
from getitune.data.entity.sample import SampleBatch
from getitune.types.export import ExportFormat


@pytest.fixture
def field_model() -> VVField:
    return VVField(
        label_info=["person", "new class"],
        data_input_params=DataInputParams(input_size=(128, 160), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0)),
        pretrained=False,
    )


def test_release_transfer(field_model: VVField, tmp_path: Path) -> None:
    source = FieldWide(2)
    with torch.no_grad():
        source.heads[0].detect[-1].weight[0].fill_(0.42)
    payload = BytesIO()
    torch.save(
        {
            "magic": "vv-field-transport/1",
            "format": "vv-field-wide/1",
            "names": ["car", "person"],
            "weights": source.state_dict(),
        },
        payload,
    )
    content = payload.getvalue()
    archive_path = tmp_path / "release.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"payload_sha256": hashlib.sha256(content).hexdigest()}))
        archive.writestr("weights.bin", content)
    initial_new_class = field_model.model.heads[0].detect[-1].weight[1].clone()
    field_model.load_pretrained(archive_path)
    torch.testing.assert_close(field_model.model.heads[0].detect[-1].weight[0], source.heads[0].detect[-1].weight[1])
    torch.testing.assert_close(field_model.model.heads[0].detect[-1].weight[1], initial_new_class)
    torch.testing.assert_close(field_model.model.stem[0].weight, source.stem[0].weight)


def test_training_and_prediction(field_model: VVField) -> None:
    images = torch.rand(1, 3, 128, 160) * 255
    batch = SampleBatch(
        images=images,
        imgs_info=[ImageInfo(img_idx=0, img_shape=(128, 160), ori_shape=(128, 160))],
        bboxes=[tv_tensors.BoundingBoxes([[10.0, 12.0, 50.0, 70.0]], format="XYXY", canvas_size=(128, 160))],
        labels=[torch.tensor([0])],
    )
    field_model.train()
    loss = field_model(batch)["loss"]
    assert torch.isfinite(loss)
    loss.backward()
    assert field_model.model.heads[0].detect[-1].weight.grad is not None
    field_model.eval()
    with torch.no_grad():
        result = field_model(batch)
        exported = field_model.forward_for_tracing(images)
    assert len(result.bboxes) == 1
    assert exported["bboxes"].shape == (1, 800, 4)
    assert exported["scores"].shape == exported["labels"].shape == (1, 800)


def test_empty_targets(field_model: VVField) -> None:
    targets = field_targets(np.empty((0, 4)), np.empty((0,), dtype=int), (128, 160), 2)
    outputs = field_model.model(torch.rand(1, 3, 128, 160) * 255)
    assert torch.isfinite(field_loss(outputs, torch.from_numpy(targets[None])))


def test_finetune_from_checkpoint_with_new_classes(field_model: VVField) -> None:
    source = VVField(label_info=["car", "bus", "train"], pretrained=False)
    checkpoint = {"state_dict": source.state_dict(), "hyper_parameters": {"label_info": asdict(source.label_info)}}
    initial_new_class = field_model.model.heads[0].detect[-1].weight.clone()
    field_model.load_state_dict_incrementally(checkpoint)
    torch.testing.assert_close(field_model.model.heads[0].detect[-1].weight, initial_new_class)
    torch.testing.assert_close(field_model.model.stem[0].weight, source.model.stem[0].weight)


def test_export_openvino(field_model: VVField, tmp_path: Path) -> None:
    import openvino as ov

    path = field_model.export(tmp_path, "field", ExportFormat.OPENVINO)
    compiled = ov.Core().compile_model(path, "CPU")
    outputs = compiled([np.zeros((1, 3, 128, 160), dtype=np.float32)])
    assert {output.any_name for output in compiled.outputs} == {"bboxes", "labels", "scores"}
    assert all(value.shape[0] == 1 for value in outputs.values())


@pytest.fixture
def field_v04_model() -> VVField:
    return VVField(
        label_info=["person", "new class"],
        model_name="vv_field_v04",
        data_input_params=DataInputParams(input_size=(128, 160), mean=(0.0, 0.0, 0.0), std=(1.0, 1.0, 1.0)),
        pretrained=False,
    )


def test_v04_release_transfer(field_v04_model: VVField, tmp_path: Path) -> None:
    source = FieldV04(2)
    with torch.no_grad():
        source.heads[0].semantic[-1].weight[1].fill_(0.42)
    path = tmp_path / "v04.pt"
    torch.save(
        {
            "format": "vv-field-0.4.0",
            "version": "0.4.0",
            "categories": [(1, "car"), (2, "person")],
            "state": source.state_dict(),
        },
        path,
    )
    initial = field_v04_model.model.heads[0].semantic[-1].weight[1].clone()
    field_v04_model.load_pretrained(path)
    torch.testing.assert_close(
        field_v04_model.model.heads[0].semantic[-1].weight[0], source.heads[0].semantic[-1].weight[1]
    )
    torch.testing.assert_close(field_v04_model.model.heads[0].semantic[-1].weight[1], initial)
    torch.testing.assert_close(field_v04_model.model.trunk.stem.stem1.conv.weight, source.trunk.stem.stem1.conv.weight)


def test_v04_training_and_padding(field_v04_model: VVField) -> None:
    images = torch.rand(1, 3, 128, 160) * 255
    batch = SampleBatch(
        images=images,
        imgs_info=[ImageInfo(img_idx=0, img_shape=(128, 160), ori_shape=(100, 160), padding=(0, 0, 0, 28))],
        bboxes=[tv_tensors.BoundingBoxes([[10.0, 12.0, 50.0, 70.0]], format="XYXY", canvas_size=(128, 160))],
        labels=[torch.tensor([0])],
    )
    running_mean = field_v04_model.model.trunk.stem.stem1.bn.running_mean.clone()
    field_v04_model.train()
    loss = field_v04_model(batch)["loss"]
    assert torch.isfinite(loss)
    loss.backward()
    assert field_v04_model.model.heads[0].semantic[-1].weight.grad is not None
    assert field_v04_model.model.trunk.stem.stem1.conv.weight.grad is None
    torch.testing.assert_close(field_v04_model.model.trunk.stem.stem1.bn.running_mean, running_mean)
    field_v04_model.eval()
    with torch.no_grad():
        result = field_v04_model(batch)
        exported = field_v04_model.forward_for_tracing(images)
    assert len(result.bboxes[0]) <= 100
    assert exported["bboxes"].shape == (1, 800, 4)


def test_v04_finetune_from_checkpoint_with_changed_classes(field_v04_model: VVField) -> None:
    source = VVField(label_info=["car", "person", "bus"], model_name="vv_field_v04", pretrained=False)
    with torch.no_grad():
        source.model.heads[0].semantic[-1].weight[1].fill_(0.42)
    checkpoint = {"state_dict": source.state_dict(), "hyper_parameters": {"label_info": asdict(source.label_info)}}
    new_class = field_v04_model.model.heads[0].semantic[-1].weight[1].clone()
    field_v04_model.load_state_dict_incrementally(checkpoint)
    torch.testing.assert_close(
        field_v04_model.model.heads[0].semantic[-1].weight[0], source.model.heads[0].semantic[-1].weight[1]
    )
    torch.testing.assert_close(field_v04_model.model.heads[0].semantic[-1].weight[1], new_class)


def test_v04_empty_and_ignored_targets(field_v04_model: VVField) -> None:
    boxes = np.array([[10, 10, 11, 40]], dtype=np.float32)
    mask, rows = field_v04_targets(boxes, np.array([0]), (128, 160), (100, 160))
    assert len(rows) == 0
    assert mask[0]
    assert not mask[31 * 40]
    padded_rows = torch.zeros(1, 32, 8)
    outputs = field_v04_model.model(torch.rand(1, 3, 128, 160) * 255)
    assert torch.isfinite(field_v04_loss(outputs, torch.from_numpy(mask[None]), padded_rows))


def test_v04_decode_respects_valid_region(field_v04_model: VVField) -> None:
    field_v04_model.eval()
    with torch.no_grad():
        outputs = field_v04_model.model(torch.rand(1, 3, 128, 160) * 255)
        boxes, labels, scores = field_v04_decode(outputs, valid_sizes=torch.tensor([[160.0, 100.0]]))
    assert boxes.shape == (1, 800, 4)
    assert labels.shape == scores.shape == (1, 800)
    assert torch.all(boxes[..., 0::2] <= 160)
    assert torch.all(boxes[..., 1::2] <= 100)


def test_v04_export_detects_right_bottom_padding() -> None:
    images = torch.full((3, 3, 128, 160), 114.0)
    images[0, :, :100, :] = 64
    images[1, :, :, :120] = 192
    sizes = field_v04_valid_sizes(images)
    torch.testing.assert_close(sizes, torch.tensor([[160.0, 100.0], [120.0, 128.0], [160.0, 128.0]]))


def test_v04_export_openvino(field_v04_model: VVField, tmp_path: Path) -> None:
    import openvino as ov

    path = field_v04_model.export(tmp_path, "field_v04", ExportFormat.OPENVINO)
    compiled = ov.Core().compile_model(path, "CPU")
    outputs = compiled([np.zeros((1, 3, 128, 160), dtype=np.float32)])
    assert {output.any_name for output in compiled.outputs} == {"bboxes", "labels", "scores"}
    assert all(value.shape[0] == 1 for value in outputs.values())
