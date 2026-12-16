# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

import numpy as np
import pytest
import zarr

from app.models import MediaStorage, Region
from app.models.ome import OmeImageMetadata, RgbProjection
from app.services.base import InvalidImageError
from app.services.ome import OmeReaderRegistry, OmeZarrReader
from app.services.ome.cache import OmeRenderCache, OmeRenderCacheConfig
from app.services.ome.rendering import OmeRender, OmeRenderingService, parse_channel_override


def _level_slice_and_scale(
    axes: str, base_scale: dict[str, float], factor: int, downsample_z: bool
) -> tuple[tuple[slice, ...], list[float]]:
    slices = []
    level_scale = []
    for axis in axes:
        if axis in ("X", "Y") or (axis == "Z" and downsample_z):
            slices.append(slice(None, None, factor))
            level_scale.append(base_scale[axis] * factor)
        else:
            slices.append(slice(None))
            level_scale.append(base_scale[axis])
    return tuple(slices), level_scale


def _make_ome_zarr(
    root: Path,
    *,
    version: str = "0.5",
    axes: str = "TZCYX",
    shape: tuple[int, ...] = (2, 2, 3, 32, 48),
    chunks: tuple[int, ...] | None = None,
    shards: tuple[int, ...] | None = None,
    levels: int = 1,
    downsample_z: bool = False,
    dtype: np.dtype[Any] | type[np.generic] = np.uint16,
    omero: dict[str, Any] | None = None,
    with_scales: bool = True,
    scale_base: dict[str, float] | None = None,
    units: dict[str, str] | None = None,
) -> tuple[Path, np.ndarray]:
    """Create a synthetic OME-Zarr v0.4 (Zarr v2) or v0.5 (Zarr v3) store."""
    zarr_format = 3 if version == "0.5" else 2
    root.mkdir(parents=True, exist_ok=True)
    group = zarr.open_group(store=root, mode="w", zarr_format=zarr_format)

    # Deterministic pixel values: t*10000 + z*1000 + c*100 + y*size_x + x
    size_x = dict(zip(axes, shape, strict=True))["X"]
    grid = np.indices(shape, dtype=np.int64)
    multipliers = {"T": 10000, "Z": 1000, "C": 100, "Y": size_x, "X": 1}
    values = sum(grid[idx] * multipliers[axis] for idx, axis in enumerate(axes))
    full_data = np.asarray(values, dtype=dtype)

    axis_types = {"T": "time", "C": "channel", "Z": "space", "Y": "space", "X": "space"}
    base_scale = {"T": 1.0, "C": 1.0, "Z": 2.0, "Y": 0.5, "X": 0.5, **(scale_base or {})}
    unit_map = {"Z": "micrometer", "Y": "micrometer", "X": "micrometer", "T": "second", **(units or {})}
    axes_meta: list[dict[str, Any]] = [
        {"name": axis.lower(), "type": axis_types[axis], **({"unit": unit_map[axis]} if axis in unit_map else {})}
        for axis in axes
    ]

    datasets: list[dict[str, Any]] = []
    for level in range(levels):
        slices, level_scale = _level_slice_and_scale(axes, base_scale, 2**level, downsample_z)
        level_data = np.ascontiguousarray(full_data[slices])
        level_chunks = (
            tuple(min(c, s) for c, s in zip(chunks, level_data.shape, strict=True))
            if chunks is not None
            else level_data.shape
        )
        kwargs: dict[str, Any] = {"chunks": level_chunks}
        if zarr_format == 3 and shards is not None:
            kwargs["shards"] = tuple(
                max(c, min(sh, s) - (min(sh, s) % c)) if min(sh, s) >= c else c
                for sh, c, s in zip(shards, level_chunks, level_data.shape, strict=True)
            )
        group.create_array(str(level), data=level_data, **kwargs)
        dataset_meta: dict[str, Any] = {"path": str(level)}
        if with_scales:
            dataset_meta["coordinateTransformations"] = [{"type": "scale", "scale": level_scale}]
        datasets.append(dataset_meta)

    multiscale = {"version": version, "name": "specimen", "axes": axes_meta, "datasets": datasets}
    if version == "0.5":
        ome_block: dict[str, Any] = {"version": "0.5", "multiscales": [multiscale]}
        if omero is not None:
            ome_block["omero"] = omero
        group.attrs["ome"] = ome_block
    else:
        group.attrs["multiscales"] = [multiscale]
        if omero is not None:
            group.attrs["omero"] = omero

    return root, full_data


def _sample_omero(size_c: int = 3) -> dict[str, Any]:
    colors = ["FF0000", "00FF00", "0000FF", "FFFFFF"]
    return {
        "channels": [
            {
                "label": f"Ch{i}",
                "color": colors[i % len(colors)],
                "window": {"min": 0, "max": 65535, "start": 100, "end": 50000},
                "active": True,
            }
            for i in range(size_c)
        ]
    }


@pytest.fixture
def reader() -> OmeZarrReader:
    return OmeZarrReader()


@pytest.mark.parametrize("version", ["0.4", "0.5"])
@pytest.mark.parametrize("use_entrypoint_file", [False, True])
def test_metadata_v04_and_v05(reader: OmeZarrReader, tmp_path: Path, version: str, use_entrypoint_file: bool) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / f"sample_{version}.zarr",
        version=version,
        axes="TZCYX",
        shape=(2, 3, 3, 32, 48),
        chunks=(1, 1, 1, 16, 16),
        levels=3,
        omero=_sample_omero(3),
    )
    entrypoint = ("zarr.json" if version == "0.5" else ".zattrs") if use_entrypoint_file else None
    storage = MediaStorage(root=store_dir, entrypoint=entrypoint)

    assert reader.probe(storage)
    with reader.open(storage) as handle:
        info = handle.info
        assert info.container_format == "ome_zarr"
        assert not info.is_big_tiff
        assert (info.size_x, info.size_y, info.size_c, info.size_z, info.size_t) == (48, 32, 3, 3, 2)
        assert info.dimension_order == "TZCYX"
        assert info.pixel_type == "uint16"
        assert len(info.channels) == 3
        assert [c.name for c in info.channels] == ["Ch0", "Ch1", "Ch2"]
        assert [c.color for c in info.channels] == ["#ff0000", "#00ff00", "#0000ff"]
        assert info.channels[0].window is not None
        assert info.channels[0].window.model_dump() == {"min": 0, "max": 65535, "start": 100, "end": 50000}
        assert len(info.pyramid_levels) == 3
        assert [(lvl.level, lvl.width, lvl.height) for lvl in info.pyramid_levels] == [
            (0, 48, 32),
            (1, 24, 16),
            (2, 12, 8),
        ]
        assert info.pyramid_levels[1].scale == [2.0, 2.0, 1.0, 1.0, 1.0]
        assert info.pyramid_levels[2].scale == [4.0, 4.0, 1.0, 1.0, 1.0]
        assert info.raw_metadata is not None
        assert json.loads(info.raw_metadata)
        assert handle.chunk_height(0) == 16
        assert handle.chunk_height(1) == 16
        assert handle.chunk_height(2) == 8


@pytest.mark.parametrize(("channel_chunk", "expected_reads"), [(3, [[0, 2]]), (1, [[2], [0]])])
def test_cached_zarr_planes_batch_only_shared_channels(
    tmp_path: Path, channel_chunk: int, expected_reads: list[list[int]]
) -> None:
    store_dir, data = _make_ome_zarr(tmp_path / "channels.zarr", chunks=(1, 1, channel_chunk, 16, 16))
    storage = MediaStorage(root=store_dir)
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    service = OmeRenderingService(Mock(), cache=cache)
    try:
        with service._acquire_handle(storage, "v1") as handle:
            assert handle.channels_share_chunks(0) is (channel_chunk > 1)
            info = OmeImageMetadata(**handle.info.model_dump(), channel_projection=RgbProjection(channels=()))
        selection = OmeRender(
            etag='"test"',
            storage=storage,
            info=info,
            settings=parse_channel_override("2|0:100$FF0000,0|0:100$00FF00"),
            z=1,
            t=1,
            level=0,
            output_size=None,
            media_id=uuid4(),
            source_version="v1",
        )
        with patch.object(handle, "read_region", wraps=handle.read_region) as read_region:
            for _ in range(2):
                planes = service._load_cached_planes(selection, (info.size_x, info.size_y))
                assert planes is not None
                np.testing.assert_array_equal([planes[2], planes[0]], data[1, 1, [2, 0]])
            assert [call.kwargs["channels"] for call in read_region.call_args_list] == expected_reads
    finally:
        cache.close()


def test_v05_sharded_read_and_chunk_height(reader: OmeZarrReader, tmp_path: Path) -> None:
    store_dir, full_data = _make_ome_zarr(
        tmp_path / "sharded.zarr",
        version="0.5",
        axes="TCZYX",
        shape=(1, 3, 2, 32, 48),
        chunks=(1, 1, 1, 8, 8),
        shards=(1, 1, 1, 16, 16),
        levels=2,
        omero=_sample_omero(3),
    )
    storage = MediaStorage(root=store_dir, entrypoint="zarr.json")

    assert reader.probe(storage)
    with reader.open(storage) as handle:
        assert handle.chunk_height(0) == 8
        crop = Region(x=5, y=3, width=20, height=15)
        actual = handle.read_region(level=0, region=crop, z=1, t=0, channels=[2, 0])
        expected = np.stack([full_data[0, c, 1, 3:18, 5:25] for c in (2, 0)], axis=0)
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("version", ["0.4", "0.5"])
@pytest.mark.parametrize(
    ("axes", "shape"),
    [
        ("YX", (32, 48)),
        ("CYX", (3, 32, 48)),
        ("ZCYX", (2, 3, 32, 48)),
        ("TZCYX", (2, 2, 3, 32, 48)),
        ("CTZYX", (3, 2, 2, 32, 48)),
    ],
)
def test_axes_layouts(reader: OmeZarrReader, tmp_path: Path, version: str, axes: str, shape: tuple[int, ...]) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / f"{version}_{axes}.zarr",
        version=version,
        axes=axes,
        shape=shape,
        chunks=tuple(min(s, 16) if a in ("Y", "X") else 1 for a, s in zip(axes, shape, strict=True)),
    )
    storage = MediaStorage(root=store_dir)
    with reader.open(storage) as handle:
        info = handle.info
        size_c = dict(zip(axes, shape, strict=True)).get("C", 1)
        size_z = dict(zip(axes, shape, strict=True)).get("Z", 1)
        size_t = dict(zip(axes, shape, strict=True)).get("T", 1)
        assert (info.size_x, info.size_y, info.size_c, info.size_z, info.size_t) == (48, 32, size_c, size_z, size_t)
        assert len(info.channels) == size_c
        assert info.channels[0].window is not None
        assert info.channels[0].window.model_dump() == {"min": 0.0, "max": 65535.0, "start": 0.0, "end": 65535.0}
        z_idx = size_z - 1
        t_idx = size_t - 1
        actual = handle.read_region(z=z_idx, t=t_idx)
        y, x = np.indices((32, 48))
        expected = np.asarray(
            [t_idx * 10000 + z_idx * 1000 + c * 100 + y * 48 + x for c in range(size_c)],
            dtype=np.uint16,
        )
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("version", ["0.4", "0.5"])
@pytest.mark.parametrize("channels", [None, [2, 0], [1], [1, 1], []])
@pytest.mark.parametrize("crop", [None, Region(x=3, y=2, width=17, height=19)])
@pytest.mark.parametrize("output_size", [None, (7, 5)])
def test_read_region_options(
    reader: OmeZarrReader,
    tmp_path: Path,
    version: str,
    channels: list[int] | None,
    crop: Region | None,
    output_size: tuple[int, int] | None,
) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / f"opts_{version}.zarr",
        version=version,
        axes="TZCYX",
        shape=(2, 2, 3, 32, 48),
        chunks=(1, 1, 1, 16, 16),
    )
    with reader.open(MediaStorage(root=store_dir)) as handle:
        actual = handle.read_region(z=1, t=1, channels=channels, region=crop, output_size=output_size)

    y, x = np.indices((32, 48))
    selected = list(range(3)) if channels is None else channels
    expected = np.asarray([10000 + 1000 + c * 100 + y * 48 + x for c in selected], dtype=np.uint16).reshape(
        len(selected), 32, 48
    )
    if crop is not None:
        expected = expected[:, crop.y : crop.y + crop.height, crop.x : crop.x + crop.width]
    if output_size is not None:
        w, h = output_size
        expected = expected[
            :,
            np.linspace(0, expected.shape[1] - 1, h, dtype=int)[:, None],
            np.linspace(0, expected.shape[2] - 1, w, dtype=int),
        ]
    np.testing.assert_array_equal(actual, expected)
    assert actual.dtype == np.uint16


@pytest.mark.parametrize("level", [0, 1, 2])
@pytest.mark.parametrize("channels", [[2, 0], []])
@pytest.mark.parametrize("crop", [None, Region(x=2, y=1, width=7, height=5)])
def test_sampled_output_regions_preserve_global_grid(
    reader: OmeZarrReader, tmp_path: Path, level: int, channels: list[int], crop: Region | None
) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / "pyramid.zarr",
        version="0.5",
        axes="TZCYX",
        shape=(2, 2, 3, 32, 48),
        chunks=(1, 1, 1, 8, 8),
        levels=3,
    )
    with reader.open(MediaStorage(root=store_dir)) as handle:
        expected = handle.read_region(level=level, region=crop, z=1, t=1, channels=channels, output_size=(3, 2))
        regions = [
            handle.read_region(
                level=level,
                region=crop,
                z=1,
                t=1,
                channels=channels,
                output_size=(3, 2),
                output_region=Region(x=1, y=y, width=2, height=1),
            )
            for y in range(2)
        ]
    np.testing.assert_array_equal(np.concatenate(regions, axis=1), expected[:, :, 1:])


def test_3d_z_pyramid_maps_z_index(reader: OmeZarrReader, tmp_path: Path) -> None:
    store_dir, full_data = _make_ome_zarr(
        tmp_path / "z_pyramid.zarr",
        version="0.5",
        axes="ZCYX",
        shape=(8, 2, 32, 48),
        chunks=(1, 1, 16, 16),
        levels=2,
        downsample_z=True,
    )
    with reader.open(MediaStorage(root=store_dir)) as handle:
        # Level 1 has 4 Z slices (0, 2, 4, 6 of level 0); z=6 maps to level-1 index 3.
        actual = handle.read_region(level=1, z=6, t=0, channels=[1])
        expected = full_data[6:7, 1:2, ::2, ::2].reshape(1, 16, 24)
        np.testing.assert_array_equal(actual, expected)


def test_max_segment_bytes_enforced(tmp_path: Path) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / "chunk_cap.zarr",
        version="0.5",
        axes="CYX",
        shape=(2, 32, 48),
        chunks=(1, 32, 48),  # 32 * 48 * 2 bytes = 3072 bytes
    )
    small_cap_reader = OmeZarrReader(max_segment_bytes=1024)
    with (
        small_cap_reader.open(MediaStorage(root=store_dir)) as handle,
        pytest.raises(InvalidImageError, match="1024-byte read/decode limit"),
    ):
        handle.read_region(level=0)

    large_cap_reader = OmeZarrReader(max_segment_bytes=4096)
    with large_cap_reader.open(MediaStorage(root=store_dir)) as handle:
        result = handle.read_region(level=0)
        assert result.shape == (2, 32, 48)


def test_max_segment_bytes_enforced_for_sharded_arrays(tmp_path: Path) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / "sharded_limit.zarr",
        version="0.5",
        axes="CYX",
        shape=(2, 32, 48),
        chunks=(1, 8, 8),  # inner chunk: 8 * 8 * 2 = 128 bytes
        shards=(1, 32, 48),  # physical shard: 32 * 48 * 2 = 3072 bytes
    )
    # Cap sits well above the 128-byte inner chunk, but below the 3072-byte shard.
    shard_capped_reader = OmeZarrReader(max_segment_bytes=1024)
    with (
        shard_capped_reader.open(MediaStorage(root=store_dir)) as handle,
        pytest.raises(InvalidImageError, match="1024-byte read/decode limit"),
    ):
        handle.read_region(level=0)

    large_cap_reader = OmeZarrReader(max_segment_bytes=4096)
    with large_cap_reader.open(MediaStorage(root=store_dir)) as handle:
        result = handle.read_region(level=0)
        assert result.shape == (2, 32, 48)


def test_excessive_channel_count_rejected_without_omero_metadata(reader: OmeZarrReader, tmp_path: Path) -> None:
    store_dir = tmp_path / "sparse_many_channels.zarr"
    group = zarr.open_group(store=store_dir, mode="w", zarr_format=3)
    group.create_array("0", shape=(1_000_000_000, 8, 8), chunks=(1, 8, 8), dtype="uint8")
    group.attrs["ome"] = {
        "version": "0.5",
        "multiscales": [
            {
                "axes": [
                    {"name": "c", "type": "channel"},
                    {"name": "y", "type": "space"},
                    {"name": "x", "type": "space"},
                ],
                "datasets": [{"path": "0"}],
            }
        ],
    }
    with pytest.raises(InvalidImageError, match="channel limit"):
        reader.open(MediaStorage(root=store_dir))


def test_invalid_selections_and_series_rejected(reader: OmeZarrReader, tmp_path: Path) -> None:
    store_dir, _ = _make_ome_zarr(
        tmp_path / "bounds.zarr",
        version="0.5",
        axes="TZCYX",
        shape=(2, 2, 3, 16, 24),
    )
    storage = MediaStorage(root=store_dir)
    with pytest.raises(ValueError, match="Only OME series 0"):
        reader.open(storage, series=1)

    with reader.open(storage) as handle:
        with pytest.raises(ValueError, match="out of range"):
            handle.read_region(level=1)
        assert handle.chunk_height(1) is None
        with pytest.raises(ValueError, match="out of range"):
            handle.read_region(z=2)
        with pytest.raises(ValueError, match="out of range"):
            handle.read_region(t=2)
        with pytest.raises(ValueError, match="out of range"):
            handle.read_region(channels=[3])
        with pytest.raises(ValueError, match="extends beyond"):
            handle.read_region(region=Region(x=20, y=0, width=10, height=5))


def test_nested_entrypoint_directory(reader: OmeZarrReader, tmp_path: Path) -> None:
    archive_root = tmp_path / "extracted"
    _make_ome_zarr(archive_root / "sample.ome.zarr", version="0.5", axes="CYX", shape=(3, 16, 24))
    storage = MediaStorage(root=archive_root, entrypoint="sample.ome.zarr/zarr.json")

    assert reader.probe(storage)
    with reader.open(storage) as handle:
        assert (handle.info.size_x, handle.info.size_y, handle.info.size_c) == (24, 16, 3)
        assert handle.read_region().shape == (3, 16, 24)


def test_probe_rejects_non_ome_and_invalid_stores(reader: OmeZarrReader, tmp_path: Path) -> None:
    # Plain Zarr v3 group without OME metadata
    plain_zarr = tmp_path / "plain.zarr"
    group = zarr.open_group(store=plain_zarr, mode="w", zarr_format=3)
    group.create_array("0", data=np.zeros((8, 8), dtype=np.uint8))
    assert not reader.probe(MediaStorage(root=plain_zarr))

    # HCS plate without multiscales
    plate = tmp_path / "plate.zarr"
    plate.mkdir()
    (plate / "zarr.json").write_text(
        json.dumps({"zarr_format": 3, "node_type": "group", "attributes": {"ome": {"version": "0.5", "plate": {}}}}),
        encoding="utf-8",
    )
    assert not reader.probe(MediaStorage(root=plate))

    # Malformed JSON
    broken = tmp_path / "broken.zarr"
    broken.mkdir()
    (broken / "zarr.json").write_text("{not valid json", encoding="utf-8")
    assert not reader.probe(MediaStorage(root=broken))

    # Non-existent path
    assert not reader.probe(MediaStorage(root=tmp_path / "missing.zarr"))


def test_open_rejects_path_escape_and_symlink_escape(reader: OmeZarrReader, tmp_path: Path) -> None:
    # Dataset path escaping store root via ..
    escape_dir = tmp_path / "escape.zarr"
    escape_dir.mkdir()
    (escape_dir / "zarr.json").write_text(
        json.dumps(
            {
                "zarr_format": 3,
                "node_type": "group",
                "attributes": {
                    "ome": {
                        "version": "0.5",
                        "multiscales": [
                            {
                                "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}],
                                "datasets": [{"path": "../outside"}],
                            }
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(InvalidImageError, match="Invalid OME-Zarr dataset path"):
        reader.open(MediaStorage(root=escape_dir))

    # Absolute dataset path must be rejected even when the corresponding relative array exists in the store
    abs_dir, _ = _make_ome_zarr(tmp_path / "absolute_path.zarr", version="0.5", axes="YX", shape=(8, 8))
    abs_meta = json.loads((abs_dir / "zarr.json").read_text(encoding="utf-8"))
    abs_meta["attributes"]["ome"]["multiscales"][0]["datasets"][0]["path"] = "/0"
    (abs_dir / "zarr.json").write_text(json.dumps(abs_meta), encoding="utf-8")
    with pytest.raises(InvalidImageError, match="Invalid OME-Zarr dataset path"):
        reader.open(MediaStorage(root=abs_dir))

    # Symlink escaping store root
    outside = tmp_path / "outside_array"
    outside_group = zarr.open_group(store=outside, mode="w", zarr_format=3)
    outside_group.create_array("0", data=np.zeros((8, 8), dtype=np.uint8))

    sym_dir = tmp_path / "symlink.zarr"
    sym_dir.mkdir()
    (sym_dir / "zarr.json").write_text(
        json.dumps(
            {
                "zarr_format": 3,
                "node_type": "group",
                "attributes": {
                    "ome": {
                        "version": "0.5",
                        "multiscales": [
                            {
                                "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}],
                                "datasets": [{"path": "0"}],
                            }
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    os.symlink(outside / "0", sym_dir / "0")
    with pytest.raises(InvalidImageError, match="escapes"):
        reader.open(MediaStorage(root=sym_dir))


def test_open_rejects_inconsistent_pyramid_channels(reader: OmeZarrReader, tmp_path: Path) -> None:
    store_dir = tmp_path / "bad_pyramid.zarr"
    group = zarr.open_group(store=store_dir, mode="w", zarr_format=3)
    group.create_array("0", data=np.zeros((3, 16, 16), dtype=np.uint8))
    group.create_array("1", data=np.zeros((2, 8, 8), dtype=np.uint8))
    group.attrs["ome"] = {
        "version": "0.5",
        "multiscales": [
            {
                "axes": [
                    {"name": "c", "type": "channel"},
                    {"name": "y", "type": "space"},
                    {"name": "x", "type": "space"},
                ],
                "datasets": [{"path": "0"}, {"path": "1"}],
            }
        ],
    }
    with pytest.raises(InvalidImageError, match="preserve C and T dimensions"):
        reader.open(MediaStorage(root=store_dir))


def test_registry_selects_ome_zarr_reader_and_propagates_max_segment_bytes(tmp_path: Path) -> None:
    store_dir, _ = _make_ome_zarr(tmp_path / "reg.zarr", version="0.5", axes="CYX", shape=(2, 16, 16))
    registry = OmeReaderRegistry(max_segment_bytes=512)
    storage = MediaStorage(root=store_dir, entrypoint="zarr.json")

    selected = registry.get_reader(storage)
    assert isinstance(selected, OmeZarrReader)
    with selected.open(storage) as handle, pytest.raises(InvalidImageError, match="512-byte"):
        handle.read_region()
