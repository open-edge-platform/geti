# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
from typing import Literal
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import tifffile
import zarr

from app.models import MediaStorage
from app.models.media import ImageFormat
from app.models.ome import OmeImageInfo, RgbChannelAssignment, RgbProjection
from app.services.ome import OmeReaderRegistry, OmeTiffReader, OmeZarrReader
from app.services.ome.ingest import _find_archive_entrypoint, create_ingest_thumbnail


def test_thumbnail_uses_lowest_level_and_mid_plane():
    handle = MagicMock()
    handle.info = OmeImageInfo(
        size_x=5,
        size_y=4,
        size_c=1,
        dimension_order="XYCZT",
        pixel_type="uint16",
        channels=[{"index": 0, "window": {"min": 0, "max": 65535}}],
        size_z=5,
        size_t=3,
        pyramid_levels=[{"level": 0, "width": 5, "height": 4}, {"level": 1, "width": 2, "height": 2}],
    )
    handle.read_region.return_value = np.array([[[0, 65535], [32768, 0]]], dtype=np.uint16)
    thumbnail = create_ingest_thumbnail(
        handle, RgbProjection(channels=(RgbChannelAssignment(channel=0, target="red"),))
    )
    handle.read_region.assert_called_once_with(level=1, z=2, t=1, channels=[0])
    rgb = np.asarray(thumbnail)
    assert rgb.tolist() == [[[0, 0, 0], [255, 0, 0]], [[127, 0, 0], [0, 0, 0]]]


def test_large_non_pyramidal_thumbnail_uses_reader_downsampling():
    handle = MagicMock()
    handle.info = OmeImageInfo(size_x=40000, size_y=30000, size_c=1, dimension_order="XYCZT", pixel_type="uint16")
    handle.read_region.return_value = np.full((1, 192, 256), 65535, dtype=np.uint16)
    thumbnail = create_ingest_thumbnail(
        handle, RgbProjection(channels=(RgbChannelAssignment(channel=0, target="red"),))
    )
    assert thumbnail.size == (256, 192)
    assert thumbnail.getpixel((0, 0)) == (255, 0, 0)
    handle.read_region.assert_called_once_with(level=0, z=0, t=0, channels=[0], output_size=(256, 192))


@pytest.mark.parametrize("layout", ["single_strip", "strips", "tiles"])
def test_large_thumbnail_decodes_each_segment_once(tmp_path, layout):
    path = tmp_path / "large.ome.tiff"
    pixels = np.arange(1152 * 1536, dtype=np.uint16).reshape(1152, 1536)
    tifffile.imwrite(
        path,
        pixels,
        ome=True,
        photometric="minisblack",
        metadata={"axes": "YX"},
        compression="lzw",
        rowsperstrip=384 if layout == "strips" else 1152,
        tile=(128, 128) if layout == "tiles" else None,
    )
    with OmeTiffReader().open(MediaStorage(root=path)) as handle:
        keyframe = handle._tiff.series[0].keyframe
        with (
            patch.object(keyframe, "decode", wraps=keyframe.decode) as decode,
            patch.object(tifffile.FileHandle, "read", autospec=True, side_effect=tifffile.FileHandle.read) as read,
            patch.object(tifffile.TiffPageSeries, "asarray", side_effect=AssertionError("eager read")),
        ):
            thumbnail = create_ingest_thumbnail(
                handle, RgbProjection(channels=(RgbChannelAssignment(channel=0, target="red"),))
            )
        decoded_indices = [call.args[1] for call in decode.call_args_list if call.args[0] is not None]
        expected_decodes = {"single_strip": 1, "strips": 3, "tiles": 108}[layout]
        assert len(decoded_indices) == len(set(decoded_indices)) == expected_decodes
        assert read.call_count == expected_decodes

    xs = np.linspace(0, 1535, 256, dtype=int)
    ys = np.linspace(0, 1151, 192, dtype=int)
    expected = (pixels[ys[:, None], xs].astype(np.float64) * (255.0 / 65535)).astype(np.uint8)
    assert thumbnail.size == (256, 192)
    np.testing.assert_array_equal(np.asarray(thumbnail)[..., 0], expected)
    assert not np.asarray(thumbnail)[..., 1:].any()


def _write_minimal_zarr_store(store_dir: Path, *, zarr_format: Literal[2, 3]) -> None:
    store_dir.mkdir(parents=True, exist_ok=True)
    group = zarr.open_group(store_dir, mode="w", zarr_format=zarr_format)
    arr = group.create_array(
        "0",
        shape=(1, 4, 4),
        chunks=(1, 4, 4),
        dtype="uint8",
        dimension_names=("c", "y", "x") if zarr_format == 3 else None,
    )
    arr[...] = np.zeros((1, 4, 4), dtype=np.uint8)
    multiscales = [
        {
            "version": "0.5" if zarr_format == 3 else "0.4",
            "axes": [
                {"name": "c", "type": "channel"},
                {"name": "y", "type": "space"},
                {"name": "x", "type": "space"},
            ],
            "datasets": [
                {"path": "0", "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0, 1.0]}]},
            ],
        }
    ]
    if zarr_format == 3:
        group.attrs["ome"] = {"version": "0.5", "multiscales": multiscales}
    else:
        group.attrs["multiscales"] = multiscales


def test_find_archive_entrypoint_prefers_zarr_json_at_same_depth(tmp_path: Path) -> None:
    registry = OmeReaderRegistry((OmeTiffReader(), OmeZarrReader()))
    # Place v0.4 in a lexically earlier sibling directory ("a") and v0.5 in "b" at the same depth.
    _write_minimal_zarr_store(tmp_path / "a", zarr_format=2)
    _write_minimal_zarr_store(tmp_path / "b", zarr_format=3)

    storage = _find_archive_entrypoint(tmp_path, registry, expected_format=ImageFormat.OME_ZARR)
    assert storage.entrypoint == Path("b/zarr.json")


def test_find_archive_entrypoint_prefers_shallower_zattrs_over_deeper_zarr_json(tmp_path: Path) -> None:
    registry = OmeReaderRegistry((OmeTiffReader(), OmeZarrReader()))
    _write_minimal_zarr_store(tmp_path, zarr_format=2)
    _write_minimal_zarr_store(tmp_path / "nested", zarr_format=3)

    storage = _find_archive_entrypoint(tmp_path, registry, expected_format=ImageFormat.OME_ZARR)
    assert storage.entrypoint == Path(".zattrs")
