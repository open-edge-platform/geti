# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from app.models import Region
from app.services.base import InvalidImageError
from app.services.ome.png import write_png


@pytest.mark.parametrize("components", [1, 3])
@pytest.mark.parametrize("compress_level", [1, 6])
def test_png_encodes_split_regions_without_seams(components, compress_level):
    pixels = np.arange(5 * 7 * components, dtype=np.uint8).reshape(5, 7, components)
    regions = [
        Region(x=x, y=y, width=width, height=height) for y, height in [(0, 3), (3, 2)] for x, width in [(0, 4), (4, 3)]
    ]
    stream = BytesIO()
    write_png(
        stream,
        (7, 5),
        components,
        [
            (region, pixels[region.y : region.y + region.height, region.x : region.x + region.width])
            for region in regions
        ],
        compress_level=compress_level,
    )
    with Image.open(BytesIO(stream.getvalue())) as image:
        assert image.mode == ("RGB" if components == 3 else "L")
        np.testing.assert_array_equal(np.asarray(image), pixels if components == 3 else pixels[:, :, 0])


@pytest.mark.parametrize("compress_level", [-1, 10])
def test_png_rejects_invalid_compression_level(compress_level):
    with pytest.raises(ValueError, match="compression level"):
        write_png(BytesIO(), (1, 1), 3, [], compress_level=compress_level)


@pytest.mark.parametrize(
    "regions",
    [
        [],
        [(Region(x=1, y=0, width=1, height=1), np.zeros((1, 1, 3), dtype=np.uint8))],
        [(Region(x=0, y=0, width=2, height=1), np.zeros((1, 1, 3), dtype=np.uint8))],
        [(Region(x=0, y=0, width=2, height=1), np.zeros((1, 2, 3), dtype=np.float64))],
        [(Region(x=0, y=0, width=1, height=1), np.zeros((1, 1, 3), dtype=np.uint8))],
    ],
)
def test_png_rejects_incomplete_or_invalid_regions(regions):
    with pytest.raises(InvalidImageError):
        write_png(BytesIO(), (2, 1), 3, regions)
