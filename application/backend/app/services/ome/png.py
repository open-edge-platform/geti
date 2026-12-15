# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Incremental PNG encoding shared by OME display and training projections."""

import struct
import zlib
from collections.abc import Iterable, Iterator
from typing import BinaryIO

import numpy as np

from app.models import Region
from app.services.base import InvalidImageError


def _encode_chunk(kind: bytes, content: bytes) -> bytes:
    return struct.pack(">I", len(content)) + kind + content + struct.pack(">I", zlib.crc32(content, zlib.crc32(kind)))


def _validate_png_region(
    region: Region,
    pixels: np.ndarray,
    *,
    size: tuple[int, int],
    components: int,
    cursor: tuple[int, int],
    row_height: int | None,
) -> None:
    width, height = size
    x, y = cursor
    if (
        region.x != x
        or region.y != y
        or region.x + region.width > width
        or region.y + region.height > height
        or pixels.shape != (region.height, region.width, components)
        or pixels.dtype != np.uint8
        or (x and row_height is not None and region.height != row_height)
    ):
        raise InvalidImageError("OME PNG regions have unexpected dimensions or order.")


def iter_png_chunks(
    size: tuple[int, int],
    components: int,
    regions: Iterable[tuple[Region, np.ndarray]],
    *,
    compress_level: int = 6,
) -> Iterator[bytes]:
    """Yield PNG byte chunks incrementally without buffering the full image in memory.

    The PNG header is buffered until the first complete scanline strip is consumed and
    compressed so callers priming the iterator detect reader/pixel errors before
    committing an HTTP 200 streaming response.
    """
    width, height = size
    if min(width, height) <= 0 or components not in (1, 3):
        raise InvalidImageError("Invalid OME PNG dimensions or components.")
    if not 0 <= compress_level <= 9:
        raise ValueError("Invalid PNG compression level.")
    header: bytes | None = b"\x89PNG\r\n\x1a\n" + _encode_chunk(
        b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2 if components == 3 else 0, 0, 0, 0)
    )
    compressor = zlib.compressobj(level=compress_level)
    scanlines: np.ndarray | None = None
    row_view: np.ndarray | None = None
    x = y = 0
    for region, pixels in regions:
        _validate_png_region(
            region,
            pixels,
            size=size,
            components=components,
            cursor=(x, y),
            row_height=scanlines.shape[0] if scanlines is not None else None,
        )
        if scanlines is None or row_view is None or scanlines.shape[0] != region.height:
            scanlines = np.empty((region.height, width * components + 1), dtype=np.uint8)
            scanlines[:, 0] = 0
            row_view = scanlines[:, 1:].reshape(region.height, width, components)
        row_view[:, x : x + region.width] = pixels
        x += region.width
        if x == width:
            compressed = compressor.compress(memoryview(scanlines))
            if compressed:
                chunk = _encode_chunk(b"IDAT", compressed)
                yield (header + chunk) if header is not None else chunk
                header = None
            x = 0
            y += region.height
        del pixels
    if x or y != height:
        raise InvalidImageError("OME PNG regions do not cover the complete image.")
    trailer = _encode_chunk(b"IDAT", compressor.flush()) + _encode_chunk(b"IEND", b"")
    yield (header + trailer) if header is not None else trailer


def write_png(
    stream: BinaryIO,
    size: tuple[int, int],
    components: int,
    regions: Iterable[tuple[Region, np.ndarray]],
    *,
    compress_level: int = 6,
) -> None:
    """Encode ordered uint8 regions as PNG scanlines without allocating a full image."""
    for chunk in iter_png_chunks(size, components, regions, compress_level=compress_level):
        stream.write(chunk)
