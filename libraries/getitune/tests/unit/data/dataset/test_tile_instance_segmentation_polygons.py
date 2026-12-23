# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Instance segmentation tiling works on polygons: tile-size masks for training, RLE ground truth for evaluation."""

from __future__ import annotations

import dataclasses
import json
from typing import Any, cast

import numpy as np
import polars as pl
import pytest
import torch
from getidata import Dataset
from getidata.export_import import import_dataset
from PIL import Image
from torchvision import tv_tensors
from torchvision.transforms import v2

from getitune.backend.lightning.tools import tile_merge
from getitune.backend.lightning.tools.tile_merge import InstanceSegTileMerge
from getitune.config.data import TileConfig
from getitune.data.augmentation.pipeline import CPUAugmentationPipeline
from getitune.data.augmentation.transforms import RandomIoUCrop, Resize
from getitune.data.dataset.instance_segmentation import InstanceSegDataset
from getitune.data.dataset.tile import TileDatasetFactory
from getitune.data.entity.sample import (
    InstanceSegmentationPolygonSample,
    InstanceSegmentationSample,
    PredictionBatch,
)
from getitune.data.entity.tile import TileInstSegDataEntity
from getitune.data.utils.structures.mask.mask_util import RLEMasks, polygon_to_bitmap

WIDTH, HEIGHT = 800, 600
POLYGONS = [
    [50, 50, 150, 50, 150, 150, 50, 150],  # inside the top-left tile
    [380, 100, 460, 100, 460, 200, 380, 200],  # straddles the vertical tile edge at x=400
]


@pytest.fixture
def coco_root(tmp_path):
    (tmp_path / "images" / "train").mkdir(parents=True)
    (tmp_path / "annotations").mkdir()
    Image.fromarray(np.full((HEIGHT, WIDTH, 3), 90, dtype=np.uint8)).save(tmp_path / "images" / "train" / "a.png")
    coco = {
        "images": [{"id": 1, "file_name": "a.png", "width": WIDTH, "height": HEIGHT}],
        "categories": [{"id": 1, "name": "thing"}],
        "annotations": [
            {
                "id": i + 1,
                "image_id": 1,
                "category_id": 1,
                "iscrowd": 0,
                "segmentation": [p],
                "bbox": [min(p[0::2]), min(p[1::2]), max(p[0::2]) - min(p[0::2]), max(p[1::2]) - min(p[1::2])],
                "area": 1,
            }
            for i, p in enumerate(POLYGONS)
        ],
    }
    (tmp_path / "annotations" / "instances_train.json").write_text(json.dumps(coco))
    return tmp_path


CFG = TileConfig(
    enable_tiler=True, enable_adaptive_tiling=False, tile_size=(400, 400), overlap=0.0, min_object_ratio_thr=0.3
)


def _as_subset(dataset: Dataset, name: str) -> Dataset:
    frame = dataset.df.with_columns(pl.lit(name).cast(dataset.df.schema["subset"]).alias("subset"))
    return Dataset.from_dataframe(df=frame, dtype_or_schema=dataset.dtype, schema=dataset.schema)


def test_training_tiles_stay_polygon_native(coco_root):
    from getitune.data.augmentation.pipeline import CPUAugmentationPipeline
    from getitune.data.augmentation.transforms import Resize

    # Even when a Resize transform previously enabled polygon rasterization, tiling keeps training tiles polygon-native.
    resize = Resize(size=(128, 128), resize_targets=True)
    dataset = TileDatasetFactory.create(
        InstanceSegDataset(dm_subset=import_dataset(coco_root), transforms=CPUAugmentationPipeline([resize])),
        CFG,
    )

    assert isinstance(dataset, InstanceSegDataset)
    assert not dataset.rasterize_polygons
    samples = [dataset._read_dm_item(i) for i in range(len(dataset))]
    assert len(samples) == 2  # training keeps only the tiles that hold an object
    for sample in samples:
        assert isinstance(sample, InstanceSegmentationPolygonSample)
        height, width = sample.image.shape[-2:]
        assert isinstance(sample.polygons, tv_tensors.KeyPoints)
        assert sample.polygons.canvas_size == (height, width)
        assert sample.label is not None
        assert len(sample.polygons) == len(sample.bboxes) == len(sample.label)
    top_left, top_right = samples
    assert isinstance(top_left, InstanceSegmentationPolygonSample)
    assert isinstance(top_right, InstanceSegmentationPolygonSample)
    assert top_left.polygons is not None
    assert top_right.polygons is not None
    # the straddling polygon keeps 75% of its area in the right tile and only 25% (< 0.3) in the left one
    tl_hw = (int(top_left.image.shape[-2]), int(top_left.image.shape[-1]))
    tr_hw = (int(top_right.image.shape[-2]), int(top_right.image.shape[-1]))
    tl_masks = RLEMasks.from_polygons(top_left.polygons, tl_hw).to_dense()
    tr_masks = RLEMasks.from_polygons(top_right.polygons, tr_hw).to_dense()
    assert [int(m.sum()) for m in tl_masks] == [100 * 100]
    assert [int(m.sum()) for m in tr_masks] == [60 * 100]


def test_training_tiles_rasterize_when_mask_format_requested(coco_root):
    dataset = TileDatasetFactory.create(
        InstanceSegDataset(dm_subset=import_dataset(coco_root), annotation_format="mask"),
        CFG,
    )

    assert isinstance(dataset, InstanceSegDataset)
    assert dataset.rasterize_polygons
    samples = [dataset._read_dm_item(i) for i in range(len(dataset))]
    assert len(samples) == 2
    for sample in samples:
        assert isinstance(sample, InstanceSegmentationSample)
        height, width = sample.image.shape[-2:]
        assert sample.masks is not None
        assert tuple(sample.masks.shape[-2:]) == (height, width)


def test_full_image_training_tile_gets_masks_rasterized_at_model_size(coco_root):
    """The whole-image tile must not rasterize its masks at image size, which is gigabytes for large images."""
    transforms = CPUAugmentationPipeline([Resize(size=(100, 100))])
    cfg = dataclasses.replace(CFG, with_full_img=True)
    dataset = TileDatasetFactory.create(
        InstanceSegDataset(dm_subset=import_dataset(coco_root), transforms=transforms, annotation_format="mask"),
        cfg,
    )

    samples = [cast("InstanceSegmentationSample", dataset._read_dm_item(i)) for i in range(len(dataset))]

    # (image size, mask count, mask size) of every sample; masks are `None` only for samples without annotations
    seen = [
        (tuple(s.image.shape[-2:]), len(s.masks), tuple(s.masks.shape[-2:])) for s in samples if s.masks is not None
    ]
    assert len(seen) == len(samples)
    full = [item for item in seen if item[0] == (HEIGHT, WIDTH)]
    tiles = [item for item in seen if item[0] != (HEIGHT, WIDTH)]
    assert full == [((HEIGHT, WIDTH), 2, (100, 100))]
    # Regular tiles are untouched: masks at tile size, not at the model size.
    assert tiles
    assert all(image_size == mask_size for image_size, _, mask_size in tiles)


def test_full_image_training_tile_keeps_deferred_masks_for_zoom_out_and_crop_pipelines(coco_root):
    """RF-DETR-Seg style pipelines rasterize masks at the resize, after zoom-out and crop: also for the full image."""
    transforms = CPUAugmentationPipeline(
        [
            v2.RandomZoomOut(fill=0, p=1.0),
            RandomIoUCrop(),
            v2.SanitizeBoundingBoxes(min_size=1),
            Resize(size=(100, 100)),
        ]
    )
    cfg = dataclasses.replace(CFG, with_full_img=True)
    dataset = TileDatasetFactory.create(
        InstanceSegDataset(dm_subset=import_dataset(coco_root), transforms=transforms, annotation_format="mask"),
        cfg,
    )

    assert isinstance(dataset, InstanceSegDataset)
    assert dataset._defer_masks
    torch.manual_seed(0)
    samples = [cast("InstanceSegmentationSample", dataset[i]) for i in range(len(dataset))]

    # Without deferral the full-image tile fails: its masks would be model-sized while the image is not.
    assert len(samples) == 3  # the full image and the two tiles with an object
    assert all(tuple(s.image.shape[-2:]) == (100, 100) for s in samples)
    assert all(s.masks is not None and tuple(s.masks.shape[-2:]) == (100, 100) for s in samples)


def test_validation_ground_truth_is_rle_and_tiles_carry_no_annotations(coco_root):
    val = _as_subset(import_dataset(coco_root), "VALIDATION")
    dataset = TileDatasetFactory.create(InstanceSegDataset(dm_subset=val), CFG)

    entity = dataset._get_item_impl(0)
    assert isinstance(entity, TileInstSegDataEntity)

    assert entity.ori_masks is not None
    assert entity.ori_polygons is None
    assert entity.ori_bboxes is not None
    assert entity.ori_labels is not None
    assert isinstance(entity.ori_masks, RLEMasks)
    polygons = np.empty(2, dtype=object)
    polygons[:] = [np.array(p, dtype=np.float32).reshape(-1, 2) for p in POLYGONS]
    assert (entity.ori_masks.to_dense().numpy() == polygon_to_bitmap(polygons, HEIGHT, WIDTH)).all()
    assert len(entity.ori_bboxes) == len(entity.ori_labels) == 2
    assert entity.entity_list is not None
    # validation tiles are also limited to the ones that hold an object
    assert len(entity.entity_list) == 2
    assert all(len(tile.masks) == 0 and len(tile.bboxes) == 0 for tile in entity.entity_list)


def _merge(monkeypatch, max_dense_bytes: int, incremental: bool = False) -> Any:  # noqa: ANN401
    monkeypatch.setattr(tile_merge, "MAX_DENSE_MASK_BYTES", max_dense_bytes)
    cfg = TileConfig(enable_tiler=True, tile_size=(400, 400), iou_threshold=0.5)
    from getidata.fields import TileInfo

    from getitune.data.entity.base import ImageInfo

    def tile_pred(mask_rows, offset) -> Any:  # noqa: ANN401
        mask = torch.zeros(len(mask_rows), 400, 400, dtype=torch.bool)
        for i, (y0, y1, x0, x1) in enumerate(mask_rows):
            mask[i, y0:y1, x0:x1] = True
        boxes = torch.tensor([[x0, y0, x1, y1] for y0, y1, x0, x1 in mask_rows], dtype=torch.float32).reshape(-1, 4)
        info = ImageInfo(img_idx=0, img_shape=(400, 400), ori_shape=(400, 400))  # pyrefly: ignore[no-matching-overload]
        batch = PredictionBatch(
            images=[torch.zeros(3, 4, 4)],
            imgs_info=[info],
            scores=[torch.tensor([0.9, 0.8][: len(mask_rows)])],
            bboxes=[boxes],  # pyrefly: ignore[bad-argument-type]
            labels=[torch.zeros(len(mask_rows), dtype=torch.long)],
            masks=[mask],  # pyrefly: ignore[bad-argument-type]
        )
        return batch, [TileInfo(source_sample_idx=0, x=offset[0], y=offset[1], width=400, height=400)]

    (a, ia), (b, ib) = (
        tile_pred([(10, 60, 20, 90), (300, 340, 300, 380)], (0, 0)),
        tile_pred([(100, 150, 50, 120)], (400, 200)),
    )
    img_info = ImageInfo(  # pyrefly: ignore[no-matching-overload]
        img_idx=0, img_shape=(HEIGHT, WIDTH), ori_shape=(HEIGHT, WIDTH)
    )  # pyrefly: ignore[no-matching-overload]
    merger = InstanceSegTileMerge([img_info], 1, cfg)
    if incremental:
        merger.add(a, ia)
        merger.add(b, ib)
        return merger.finalize()[0]
    return merger.merge([a, b], [ia, ib])[0]


def test_incremental_add_equals_merge(monkeypatch):
    whole = _merge(monkeypatch, max_dense_bytes=10**12)
    incremental = _merge(monkeypatch, max_dense_bytes=10**12, incremental=True)

    assert incremental.masks is not None
    assert incremental.scores is not None
    assert whole.scores is not None
    assert (incremental.masks == whole.masks).all()
    assert torch.equal(incremental.scores, whole.scores)


def test_merged_masks_are_rle_for_large_images_and_equal_the_dense_result(monkeypatch):
    dense = _merge(monkeypatch, max_dense_bytes=10**12)
    rle = _merge(monkeypatch, max_dense_bytes=1)

    assert not isinstance(dense.masks, RLEMasks)
    assert isinstance(rle.masks, RLEMasks)
    assert dense.masks is not None
    assert len(rle.masks) == len(dense.masks) == 3
    assert (rle.masks.to_dense() == dense.masks.as_subclass(torch.Tensor)).all()
    assert sorted(int(m.sum()) for m in dense.masks) == [40 * 80, 50 * 70, 50 * 70]
    # second tile's instance sits at its (400, 200) offset
    assert any(m[300:350, 450:520].all() for m in dense.masks)


@pytest.mark.parametrize(("resize_targets", "keep_aspect_ratio"), [(True, False), (False, False), (True, True)])
def test_stretch_resize_rasterizes_masks_at_target_size(coco_root, resize_targets, keep_aspect_ratio):
    from getitune.data.augmentation.pipeline import CPUAugmentationPipeline
    from getitune.data.augmentation.transforms import Resize

    resize = Resize(size=(128, 192), resize_targets=resize_targets, keep_aspect_ratio=keep_aspect_ratio)
    dataset = InstanceSegDataset(
        dm_subset=import_dataset(coco_root),
        transforms=CPUAugmentationPipeline([resize]),
        annotation_format="mask",
    )

    assert dataset.rasterize_polygons is resize_targets
    sample = dataset._read_dm_item(0)
    assert isinstance(sample, InstanceSegmentationSample)
    assert sample.masks is not None
    mask_size = tuple(sample.masks.shape[-2:])
    # letterbox: masks are rasterized at the content size, the Resize pads them
    content = (128, 171) if keep_aspect_ratio else (128, 192)
    assert mask_size == (content if resize_targets else (HEIGHT, WIDTH))

    out = dataset[0]
    assert isinstance(out, InstanceSegmentationSample)
    assert out.masks is not None
    if resize_targets:  # targets follow the image, so the metric sees masks in the image's space
        assert tuple(out.masks.shape[-2:]) == tuple(out.image.shape[-2:])
    else:  # ground truth stays at the original size (consumers reproject it)
        assert tuple(out.masks.shape[-2:]) == (HEIGHT, WIDTH)
    assert len(out.masks) == 2


def test_auto_annotation_format_uses_polygon_native_mode(coco_root):
    """annotation_format='auto' must activate polygon-native mode on polygon datasets without CPU rasterization."""
    from getitune.data.augmentation.pipeline import CPUAugmentationPipeline
    from getitune.data.augmentation.transforms import Resize
    from getitune.data.entity.sample import InstanceSegmentationPolygonSample

    resize = Resize(size=(128, 192), resize_targets=True, keep_aspect_ratio=False)
    dataset = InstanceSegDataset(dm_subset=import_dataset(coco_root), transforms=CPUAugmentationPipeline([resize]))

    assert dataset.annotation_format == "polygon"
    assert dataset.rasterize_polygons is False
    sample = dataset._read_dm_item(0)
    assert isinstance(sample, InstanceSegmentationPolygonSample)
    assert getattr(sample, "masks", None) is None
    assert sample.polygons is not None
    assert sample.polygons.shape[0] == 2

    out = dataset[0]
    assert isinstance(out, InstanceSegmentationPolygonSample)
    assert isinstance(out.polygons, tv_tensors.KeyPoints)
    assert tuple(out.polygons.canvas_size) == (128, 192)


def test_auto_annotation_format_falls_back_to_mask_when_polygons_empty(coco_root):
    """A dataset whose PolygonField column is all-empty must resolve 'auto' to 'mask'."""
    import polars as pl
    from getidata import Dataset

    from getitune.data.dataset.instance_segmentation import _resolve_annotation_format

    dm_ds = import_dataset(coco_root)
    poly_col = next(name for name in dm_ds.df.columns if "polygon" in name)
    empty_df = dm_ds.df.with_columns(pl.lit([], dtype=dm_ds.df.schema[poly_col]).alias(poly_col))
    empty_ds = Dataset.from_dataframe(empty_df, dm_ds.schema)

    assert _resolve_annotation_format(empty_ds, "auto") == "mask"
