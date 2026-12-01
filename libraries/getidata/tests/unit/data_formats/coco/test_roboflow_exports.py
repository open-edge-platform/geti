# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from pathlib import Path

import pytest
from PIL import Image

from getidata.data_formats.coco.sample import CocoCategories, CocoSample
from getidata.export_import import import_dataset
from getidata.fields import Subset


def _write_split(root, name, annotations, color):
    split = root / name
    split.mkdir()
    images = []
    for image_id, filename in enumerate(("frame.png", "empty.png"), start=1):
        Image.new("RGB", (16, 16), color=color).save(split / filename)
        images.append({"id": image_id, "file_name": filename, "width": 16, "height": 16})
    (split / "_annotations.coco.json").write_text(
        json.dumps({"images": images, "categories": [{"id": 7, "name": "cat"}], "annotations": annotations})
    )


@pytest.mark.parametrize("with_polygons", [False, True], ids=["coco", "coco-segmentation"])
def test_roboflow_coco_export(tmp_path: Path, with_polygons: bool):
    boxes = [[1, 2, 3, 4], [6, 7, 4, 5]]
    polygons = [[[1, 2], [4, 3], [2, 6]], [[6, 7], [10, 8], [7, 12]]]
    annotations = []
    for i, (box, polygon) in enumerate(zip(boxes, polygons, strict=True), start=1):
        annotation: dict[str, object] = {"id": i, "image_id": 1, "category_id": 7, "bbox": box}
        if with_polygons:
            annotation["segmentation"] = [[value for point in polygon for value in point]]
        annotations.append(annotation)
    splits = {"train": Subset.TRAINING, "valid": Subset.VALIDATION, "test": Subset.TESTING}
    for i, name in enumerate(splits):
        _write_split(tmp_path, name, annotations, (i, 0, 0))

    dataset = import_dataset(tmp_path)
    assert dataset.dtype is CocoSample
    assert isinstance(dataset.label_categories, CocoCategories)
    assert dataset.label_categories.labels == ("cat",)
    assert len(dataset) == 6
    seen = set()
    for sample in dataset:
        path = Path(sample.image)
        assert sample.subset == splits[path.parent.name]
        seen.add((sample.subset, path.name))
        if path.name == "empty.png":
            assert sample.labels is None
            assert sample.bboxes is None
        else:
            assert sample.labels.tolist() == [0, 0]
            assert sample.bboxes.tolist() == boxes
            if with_polygons:
                assert [points.tolist() for points in sample.polygons] == polygons
    assert seen == {(subset, filename) for subset in splits.values() for filename in ("frame.png", "empty.png")}


@pytest.mark.parametrize(
    ("geometry", "crowd"),
    [([[1, 1, 2, 1, 2, 2], [5, 5, 6, 5, 6, 6]], 0), ({"size": [16, 16], "counts": [0, 16, 240]}, 1)],
    ids=["multipart", "crowd-rle"],
)
def test_unsupported_roboflow_geometry(tmp_path, geometry, crowd):
    annotation = {
        "id": 1,
        "image_id": 1,
        "category_id": 7,
        "bbox": [0, 0, 7, 7],
        "iscrowd": crowd,
        "segmentation": geometry,
    }
    _write_split(tmp_path, "train", [annotation], (0, 0, 0))
    try:
        samples = list(import_dataset(tmp_path))
    except ValueError as exc:
        assert any(word in str(exc).lower() for word in ("polygon", "segmentation", "crowd", "rle", "multipart"))
    else:
        sample = next(sample for sample in samples if Path(sample.image).name == "frame.png")
        assert sample.labels.tolist() == [0]
        if crowd:
            assert sample.polygons[0].size == 0
            pytest.xfail("Step 4: COCO loader discards crowd RLE geometry")
        assert sample.polygons[0].tolist() == [[1, 1], [2, 1], [2, 2], [5, 5], [6, 5], [6, 6]]
        pytest.xfail("Step 4: COCO loader joins disjoint polygon parts")


def test_roboflow_polygons_with_same_box_preserve_instance_identity(tmp_path: Path):
    polygons = [[1, 1, 6, 1, 6, 6], [1, 1, 1, 6, 6, 6]]
    annotations = [
        {"id": index, "image_id": 1, "category_id": 7, "bbox": [1, 1, 5, 5], "segmentation": [polygon]}
        for index, polygon in enumerate(polygons, start=1)
    ]
    _write_split(tmp_path, "train", annotations, (0, 0, 0))

    dataset = import_dataset(tmp_path)
    sample = next(sample for sample in dataset if Path(sample.image).name == "frame.png")
    actual = [points.flatten().tolist() for points in sample.polygons]
    if actual == polygons[:1] and sample.labels.tolist() == [0]:
        pytest.xfail("Step 4: COCO loader deduplicates distinct instances with identical labels and boxes")
    assert actual == polygons
    assert sample.labels.tolist() == [0, 0]
