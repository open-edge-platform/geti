# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Saliency merge of tiles, including the whole-image tile that `with_full_img` adds as the first one."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from getitune.backend.lightning.tools.tile_merge import DetectionTileMerge
from getitune.config.data import TileConfig

TILE = 300
IMAGE_H, IMAGE_W = 700, 900
MAP = 20  # every saliency map has the model's feature-map size, whatever the tile size is


def _merger() -> DetectionTileMerge:
    return DetectionTileMerge(
        img_infos=[],
        num_classes=1,
        tile_config=TileConfig(enable_tiler=True, tile_size=(TILE, TILE)),
        explain_mode=True,
    )


def _tile_coords(*, with_full_img: bool) -> list[tuple[int, int, int, int]]:
    """Coordinates as (x, y, width, height), the way `ImageInfo.padding` carries them."""
    coords = [(0, 0, TILE, TILE), (TILE, 0, TILE, TILE), (0, TILE, TILE, TILE), (2 * TILE, 0, TILE, TILE)]
    return [(0, 0, IMAGE_W, IMAGE_H), *coords] if with_full_img else coords


@pytest.mark.parametrize("with_full_img", [False, True])
def test_merge_saliency_maps_with_and_without_the_full_image_tile(with_full_img: bool) -> None:
    coords = _tile_coords(with_full_img=with_full_img)
    maps = [np.full((1, MAP, MAP), 100.0 + i, dtype=np.float32) for i in range(len(coords))]

    merged = _merger()._merge_saliency_maps(maps, (IMAGE_H, IMAGE_W), coords)

    assert merged.shape[0] == 1
    assert merged.dtype == np.uint8
    # The merged map covers the whole image at the tile maps' resolution.
    ratio = MAP / TILE
    assert merged.shape[1:] == (int(IMAGE_H * ratio), int(IMAGE_W * ratio))


def _merge_pixel_by_pixel(maps: list[np.ndarray], coords: list[tuple[int, int, int, int]]) -> np.ndarray:
    """Reference for the overlap rule: average with what is there, else take the tile's value."""
    ratio = MAP / TILE
    merged = np.zeros((int(IMAGE_H * ratio), int(IMAGE_W * ratio)))
    for tile_map, (x, y, w, h) in zip(maps, coords):
        y_1, y_2, x_1, x_2 = int(y * ratio), int((y + h) * ratio), int(x * ratio), int((x + w) * ratio)
        resized = cv2.resize(tile_map[0], (x_2 - x_1, y_2 - y_1))
        for hi in range(y_2 - y_1):
            for wi in range(x_2 - x_1):
                old = merged[y_1 + hi, x_1 + wi]
                merged[y_1 + hi, x_1 + wi] = 0.5 * (resized[hi, wi] + old) if old != 0 else resized[hi, wi]
    min_score = merged.min()
    merged = (merged - min_score) ** 1.5
    return np.floor(255.0 / (merged.max() + 1e-12) * merged).astype(np.uint8)


@pytest.mark.parametrize("with_full_img", [False, True])
def test_merge_saliency_maps_averages_overlaps_like_the_pixel_rule(with_full_img: bool) -> None:
    coords = _tile_coords(with_full_img=with_full_img)
    rng = np.random.default_rng(0)
    maps = [rng.uniform(1, 200, (1, MAP, MAP)).astype(np.float32) for _ in coords]

    merged = _merger()._merge_saliency_maps(maps, (IMAGE_H, IMAGE_W), coords)

    np.testing.assert_array_equal(merged[0], _merge_pixel_by_pixel(maps, coords))
