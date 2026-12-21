# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Saliency merge of tiles, including the whole-image tile that `with_full_img` adds as the first one."""

from __future__ import annotations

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
