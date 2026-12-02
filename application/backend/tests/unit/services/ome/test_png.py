# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from app.models import Region
from app.services.base import InvalidImageError
from app.services.ome.png import iter_png_chunks, write_png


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


def test_iter_png_chunks_streams_incrementally_and_matches_write_png():
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8)
    regions = [(Region(x=0, y=y, width=256, height=64), pixels[y : y + 64]) for y in range(0, 256, 64)]

    chunks = list(iter_png_chunks((256, 256), 3, regions, compress_level=1))
    assert len(chunks) >= 2
    assert chunks[0].startswith(b"\x89PNG\r\n\x1a\n")

    stream = BytesIO()
    write_png(stream, (256, 256), 3, regions, compress_level=1)
    assert b"".join(chunks) == stream.getvalue()


def test_iter_png_chunks_defers_header_until_first_strip_succeeds():
    def failing_regions():
        raise InvalidImageError("first strip failed")
        yield (Region(x=0, y=0, width=16, height=16), np.zeros((16, 16, 3), dtype=np.uint8))  # pragma: no cover

    iterator = iter_png_chunks((16, 16), 3, failing_regions(), compress_level=1)
    with pytest.raises(InvalidImageError, match="first strip failed"):
        next(iterator)
