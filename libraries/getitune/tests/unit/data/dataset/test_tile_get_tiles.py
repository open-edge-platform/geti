# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Tiled item building decodes the source image once and yields the same tiles as per-tile lazy evaluation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import cv2
import numpy as np
import pytest
import torch
from getidata import Dataset, LazyImage, Sample
from getidata.data_formats.coco.sample import CocoCategories, CocoSample
from getidata.fields import ImageInfo, Subset

from getitune.config.data import TileConfig
from getitune.data.dataset.base import _ensure_chw_format
from getitune.data.dataset.detection import DetectionDataset
from getitune.data.dataset.tile import TileDataset, TileDatasetFactory

if TYPE_CHECKING:
    from pathlib import Path


def _tile_dataset(detection: DetectionDataset, **tile_config) -> TileDataset:
    # The factory is typed as returning VisionDataset; every tiled detection dataset is a TileDataset.
    return cast("TileDataset", TileDatasetFactory.create(detection, TileConfig(enable_tiler=True, **tile_config)))


def _tile_info(sample: object) -> Any:  # noqa: ANN401
    # Tile samples carry a `tile` attribute that the sample classes do not declare.
    return cast("Any", sample).tile


def _make_dataset(tmp_path: Path, subset: Subset, *, with_boxes: bool = True) -> Dataset:
    rng = np.random.default_rng(0)
    path = tmp_path / "img.png"  # lossless, so the decoded pixels are exactly the random ones
    cv2.imwrite(str(path), rng.integers(0, 255, (700, 900, 3), dtype=np.uint8))
    dataset = Dataset(CocoSample, categories={"labels": CocoCategories(labels=["a"])})
    dataset.append(
        CocoSample(
            image=LazyImage(path),
            image_info=ImageInfo(width=900, height=700),
            image_id=0,
            subset=subset,
            bboxes=np.array([[50, 60, 120, 90], [520, 400, 200, 150]] * with_boxes, dtype=np.float32).reshape(
                -1, 4
            ),  # xywh
            labels=np.array([0, 0][: 2 * with_boxes], dtype=np.uint32),
            polygons=None,
            areas=None,
            iscrowd=None,
            caption_group_ids=None,
            captions=None,
            keypoints=None,
        ),
    )
    return dataset


@pytest.fixture
def fxt_tile_dataset(tmp_path: Path):
    dataset = _make_dataset(tmp_path, Subset.TESTING)
    detection = DetectionDataset(dm_subset=dataset, transforms=None)
    return _tile_dataset(detection, tile_size=(300, 300))


def test_get_tiles_matches_per_tile_lazy_evaluation(fxt_tile_dataset) -> None:
    ds = fxt_tile_dataset
    tiles = ds.get_tiles(0)

    # The previous implementation: read every tile's lazy `image` field, then run the same per-tile steps.
    parent = ds.dm_subset.slice(0, 1)
    reference = []
    for tile in parent.transform(ds._tiling_transform, dtype=parent.dtype):
        tile.image = _ensure_chw_format(tile.image)
        object.__setattr__(tile.tile, "source_sample_idx", 0)
        reference.append(ds._apply_transforms(tile))

    assert len(tiles) == len(reference) > 1
    assert all(torch.equal(tile.image, ref.image) for tile, ref in zip(tiles, reference))


def test_get_tiles_decodes_the_source_once(fxt_tile_dataset, mocker) -> None:
    evaluated: list[str] = []
    original = Sample.evaluate_lazy_field

    def counting(self, name: str) -> object:
        evaluated.append(name)
        return original(self, name)

    mocker.patch.object(Sample, "evaluate_lazy_field", counting)
    tiles = fxt_tile_dataset.get_tiles(0)

    assert len(tiles) > 1
    assert evaluated.count("image") == 1


def test_with_full_img_decodes_the_source_once(tmp_path: Path, mocker) -> None:
    detection = DetectionDataset(dm_subset=_make_dataset(tmp_path, Subset.TESTING), transforms=None)
    dataset = _tile_dataset(detection, tile_size=(300, 300), with_full_img=True)
    evaluated: list[str] = []
    original = Sample.evaluate_lazy_field

    def counting(self, name: str) -> object:
        evaluated.append(name)
        return original(self, name)

    mocker.patch.object(Sample, "evaluate_lazy_field", counting)
    tiles = dataset.get_tiles(0)

    assert evaluated.count("image") == 1
    # The full-image tile and the regular tiles show the same pixels.
    full = tiles[0]
    for tile in tiles[1:]:
        info = _tile_info(tile)
        assert torch.equal(tile.image, full.image[:, info.y : info.y + info.height, info.x : info.x + info.width])


@pytest.mark.parametrize("subset", [Subset.TESTING, Subset.VALIDATION])
def test_with_full_img_adds_the_whole_image_as_first_tile(tmp_path: Path, subset: Subset) -> None:
    detection = DetectionDataset(dm_subset=_make_dataset(tmp_path, subset), transforms=None)
    plain = _tile_dataset(detection, tile_size=(300, 300)).get_tiles(0)
    with_full = _tile_dataset(detection, tile_size=(300, 300), with_full_img=True).get_tiles(0)

    assert len(with_full) == len(plain) + 1
    full = _tile_info(with_full[0])
    assert (full.x, full.y, full.width, full.height) == (0, 0, 900, 700)
    assert all(_tile_info(tile).width <= 300 for tile in with_full[1:])


def test_with_full_img_is_not_duplicated_when_no_tile_is_produced(tmp_path: Path) -> None:
    # No annotation on any tile: validation falls back to the whole image, which must not be added twice.
    dataset = _make_dataset(tmp_path, Subset.VALIDATION, with_boxes=False)
    detection = DetectionDataset(dm_subset=dataset, transforms=None)
    tiles = _tile_dataset(detection, tile_size=(300, 300), with_full_img=True).get_tiles(0)

    assert len(tiles) == 1


def test_with_full_img_adds_one_full_tile_per_image_to_the_training_set(tmp_path: Path) -> None:
    detection = DetectionDataset(dm_subset=_make_dataset(tmp_path, Subset.TRAINING), transforms=None)
    tiled = TileDatasetFactory.create(
        detection, TileConfig(enable_tiler=True, tile_size=(300, 300), with_full_img=True)
    ).dm_subset

    full = [item for item in tiled if item.tile.width == 900 and item.tile.height == 700]
    assert len(full) == 1
    assert len(full[0].bboxes) == 2  # annotations are kept as they are
