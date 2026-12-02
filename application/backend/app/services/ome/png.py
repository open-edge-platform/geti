# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Incremental PNG encoding shared by OME display and training projections."""

import struct
import zlib
from collections.abc import Iterable
from typing import BinaryIO

import numpy as np

from app.models import Region
from app.services.base import InvalidImageError


def _write_chunk(stream: BinaryIO, kind: bytes, content: bytes) -> None:
    stream.write(struct.pack(">I", len(content)))
    stream.write(kind)
    stream.write(content)
    stream.write(struct.pack(">I", zlib.crc32(content, zlib.crc32(kind))))


def write_png(
    stream: BinaryIO,
    size: tuple[int, int],
    components: int,
    regions: Iterable[tuple[Region, np.ndarray]],
    *,
    compress_level: int = 6,
) -> None:
    """Encode ordered uint8 regions as PNG scanlines without allocating a full image."""
    width, height = size
    if min(width, height) <= 0 or components not in (1, 3):
        raise InvalidImageError("Invalid OME PNG dimensions or components.")
    if not 0 <= compress_level <= 9:
        raise ValueError("Invalid PNG compression level.")
    stream.write(b"\x89PNG\r\n\x1a\n")
    _write_chunk(stream, b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2 if components == 3 else 0, 0, 0, 0))
    compressor = zlib.compressobj(level=compress_level)
    scanlines: np.ndarray | None = None
    row_view: np.ndarray | None = None
    x = y = 0
    for region, pixels in regions:
        if (
            region.x != x
            or region.y != y
            or region.x + region.width > width
            or region.y + region.height > height
            or pixels.shape != (region.height, region.width, components)
            or pixels.dtype != np.uint8
            or (x and scanlines is not None and region.height != scanlines.shape[0])
        ):
            raise InvalidImageError("OME PNG regions have unexpected dimensions or order.")
        if scanlines is None or row_view is None or scanlines.shape[0] != region.height:
            scanlines = np.empty((region.height, width * components + 1), dtype=np.uint8)
            scanlines[:, 0] = 0
            row_view = scanlines[:, 1:].reshape(region.height, width, components)
        row_view[:, x : x + region.width] = pixels
        x += region.width
        if x == width:
            compressed = compressor.compress(memoryview(scanlines))
            if compressed:
                _write_chunk(stream, b"IDAT", compressed)
            x = 0
            y += region.height
        del pixels
    if x or y != height:
        raise InvalidImageError("OME PNG regions do not cover the complete image.")
    _write_chunk(stream, b"IDAT", compressor.flush())
    _write_chunk(stream, b"IEND", b"")
