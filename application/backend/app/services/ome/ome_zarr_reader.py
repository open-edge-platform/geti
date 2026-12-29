# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import math
import re
from collections.abc import Sequence
from math import prod
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import numpy as np
import zarr
from numpy.typing import NDArray
from zarr.storage import LocalStore

from app.models import MediaStorage, OmeImageInfo, Region
from app.models.ome import OmeChannelInfo, OmeIntensityWindow, OmePyramidLevel
from app.services.base import InvalidImageError

from .sampling import sample_coordinates

_MAX_SEGMENT_BYTES: int = 256 * 1024 * 1024
_MAX_CHANNELS: int = 4096
_SUPPORTED_AXES: frozenset[str] = frozenset({"X", "Y", "C", "Z", "T"})
_HEX_COLOR_RE: re.Pattern[str] = re.compile(r"^#?([0-9a-fA-F]{6})$")
_METADATA_FILENAMES: tuple[str, str] = ("zarr.json", ".zattrs")

_DTYPE_TO_OME_PIXEL_TYPE: dict[str, str] = {
    "bool": "bit",
    "int8": "int8",
    "int16": "int16",
    "int32": "int32",
    "uint8": "uint8",
    "uint16": "uint16",
    "uint32": "uint32",
    "float32": "float",
    "float64": "double",
}


def _resolve_within(path: Path, root: Path, *, message: str) -> Path:
    """Resolve symlinks and reject paths outside ``root``."""
    resolved = path.resolve()
    resolved_root = root.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise InvalidImageError(message)
    return resolved


def _locate_store_and_metadata(storage: MediaStorage) -> tuple[Path, Path]:
    """Locate and validate the OME-Zarr store root and its root metadata file."""
    storage_root = storage.root.resolve()
    effective = storage.effective_path.resolve()
    if storage.is_directory:
        if not effective.is_relative_to(storage_root):
            raise InvalidImageError("OME-Zarr path is outside media storage.")
    elif effective != storage_root or not effective.is_dir():
        raise InvalidImageError("OME-Zarr storage must be a directory.")

    if effective.is_dir():
        for filename in _METADATA_FILENAMES:
            candidate = _resolve_within(
                effective / filename,
                storage_root,
                message="OME-Zarr metadata file is outside media storage.",
            )
            if candidate.is_file():
                return effective, candidate
        raise InvalidImageError("Directory does not contain OME-Zarr metadata.")

    if effective.is_file() and effective.name in _METADATA_FILENAMES:
        store_root = _resolve_within(
            effective.parent,
            storage_root,
            message="OME-Zarr store root is outside media storage.",
        )
        return store_root, effective

    raise InvalidImageError("Entrypoint is not an OME-Zarr metadata file.")


def _read_json_object(path: Path) -> tuple[str, dict[str, Any]]:
    """Read a UTF-8 JSON file and validate that its root value is an object."""
    raw_text = path.read_text(encoding="utf-8")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise InvalidImageError(f"Expected a JSON object in {path.name}.")
    return raw_text, parsed


def _parse_ngff_document(
    store_root: Path, metadata_file: Path
) -> tuple[int, str, list[dict[str, Any]], dict[str, Any] | None]:
    """Parse NGFF v0.4 (Zarr v2) or v0.5 (Zarr v3) group metadata."""
    raw_text, doc = _read_json_object(metadata_file)
    if metadata_file.name == "zarr.json":
        if doc.get("zarr_format") != 3 or doc.get("node_type") != "group":
            raise InvalidImageError("OME-Zarr v0.5 metadata must be a Zarr v3 group.")
        attributes = doc.get("attributes")
        if not isinstance(attributes, dict):
            raise InvalidImageError("OME-Zarr v0.5 group is missing attributes.")
        ome = attributes.get("ome")
        if not isinstance(ome, dict):
            raise InvalidImageError("OME-Zarr v0.5 group is missing the 'ome' metadata block.")
        zarr_format = 3
        multiscales = ome.get("multiscales")
        omero = ome.get("omero")
    else:
        zgroup_path = _resolve_within(
            store_root / ".zgroup",
            store_root,
            message="OME-Zarr .zgroup is outside store root.",
        )
        if not zgroup_path.is_file():
            raise InvalidImageError("OME-Zarr v0.4 store is missing .zgroup.")
        _, zgroup = _read_json_object(zgroup_path)
        if zgroup.get("zarr_format") != 2:
            raise InvalidImageError("OME-Zarr v0.4 .zgroup must declare zarr_format 2.")
        zarr_format = 2
        multiscales = doc.get("multiscales")
        omero = doc.get("omero")

    if not isinstance(multiscales, list) or not multiscales or not all(isinstance(m, dict) for m in multiscales):
        raise InvalidImageError("OME-Zarr metadata does not declare any image multiscales.")
    if omero is not None and not isinstance(omero, dict):
        raise InvalidImageError("OME-Zarr 'omero' metadata must be a JSON object.")
    return zarr_format, raw_text, multiscales, omero


def _parse_axes(multiscale: dict[str, Any]) -> tuple[str, ...]:
    """Validate and normalize NGFF multiscale axes to uppercase XYCZT names."""
    axes_raw = multiscale.get("axes")
    if not isinstance(axes_raw, list) or not axes_raw:
        raise InvalidImageError("OME-Zarr multiscale is missing 'axes'.")
    axes: list[str] = []
    for entry in axes_raw:
        if isinstance(entry, dict):
            name = entry.get("name")
        elif isinstance(entry, str):
            name = entry
        else:
            raise InvalidImageError("Invalid OME-Zarr axis entry.")
        if not isinstance(name, str) or not name.strip():
            raise InvalidImageError("OME-Zarr axis name must be a non-empty string.")
        normalized = name.strip().upper()
        if normalized not in _SUPPORTED_AXES:
            raise InvalidImageError(f"Unsupported OME-Zarr axis: {name!r}.")
        if normalized in axes:
            raise InvalidImageError(f"Duplicate OME-Zarr axis: {name!r}.")
        axes.append(normalized)
    if not {"X", "Y"}.issubset(axes):
        raise InvalidImageError("OME-Zarr multiscale must declare both X and Y axes.")
    return tuple(axes)


def _validate_dataset_path(store_root: Path, raw_path: Any, zarr_format: int) -> str:
    """Validate a multiscale dataset path and verify it points to a Zarr array inside the store."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise InvalidImageError("OME-Zarr dataset path must be a non-empty string.")
    if "\\" in raw_path or PureWindowsPath(raw_path).drive:
        raise InvalidImageError(f"Invalid OME-Zarr dataset path: {raw_path!r}.")
    posix_path = PurePosixPath(raw_path)
    if posix_path.is_absolute() or ".." in posix_path.parts or not posix_path.parts:
        raise InvalidImageError(f"Invalid OME-Zarr dataset path: {raw_path!r}.")
    normalized = posix_path.as_posix()
    array_dir = _resolve_within(
        store_root / normalized,
        store_root,
        message="OME-Zarr dataset path escapes the store root.",
    )
    if not array_dir.is_dir():
        raise InvalidImageError(f"OME-Zarr dataset directory does not exist: {normalized!r}.")
    meta_name = "zarr.json" if zarr_format == 3 else ".zarray"
    array_meta = _resolve_within(
        array_dir / meta_name,
        store_root,
        message="OME-Zarr array metadata escapes the store root.",
    )
    if not array_meta.is_file():
        raise InvalidImageError(f"OME-Zarr dataset is missing {meta_name}: {normalized!r}.")
    if zarr_format == 3:
        _, meta_doc = _read_json_object(array_meta)
        if meta_doc.get("node_type") != "array":
            raise InvalidImageError(f"OME-Zarr dataset is not a Zarr v3 array: {normalized!r}.")
    return normalized


def _dtype_default_range(dtype: np.dtype) -> tuple[float, float]:
    """Return the default numeric intensity range for a supported OME dtype."""
    if np.issubdtype(dtype, np.integer):
        limits = np.iinfo(dtype)
        return float(limits.min), float(limits.max)
    return 0.0, 1.0


def _parse_omero_color(raw_color: Any) -> str | None:
    """Validate and normalize an optional NGFF channel hex color."""
    if raw_color is None:
        return None
    if not isinstance(raw_color, str):
        raise InvalidImageError("OME-Zarr channel color must be a hex string.")
    match = _HEX_COLOR_RE.match(raw_color.strip())
    if match is None:
        raise InvalidImageError(f"Invalid OME-Zarr channel color: {raw_color!r}.")
    return f"#{match.group(1).lower()}"


def _parse_omero_window(raw_window: Any, default_min: float, default_max: float) -> OmeIntensityWindow:
    """Validate an optional NGFF channel intensity window."""
    if raw_window is None:
        return OmeIntensityWindow(min=default_min, max=default_max, start=default_min, end=default_max)
    if not isinstance(raw_window, dict):
        raise InvalidImageError("OME-Zarr channel window must be an object.")
    w_min = float(raw_window["min"]) if raw_window.get("min") is not None else default_min
    w_max = float(raw_window["max"]) if raw_window.get("max") is not None else default_max
    if not math.isfinite(w_min) or not math.isfinite(w_max) or w_min >= w_max:
        raise InvalidImageError("Invalid OME-Zarr channel intensity window.")
    w_start = float(raw_window["start"]) if raw_window.get("start") is not None else w_min
    w_end = float(raw_window["end"]) if raw_window.get("end") is not None else w_max
    if not math.isfinite(w_start) or not math.isfinite(w_end):
        raise InvalidImageError("Invalid OME-Zarr channel display window bounds.")
    return OmeIntensityWindow(min=w_min, max=w_max, start=w_start, end=w_end)


def _parse_omero_channels(omero: dict[str, Any] | None, dtype: np.dtype, size_c: int) -> list[OmeChannelInfo]:
    """Parse NGFF omero channel metadata, falling back to dtype ranges when absent."""
    if size_c > _MAX_CHANNELS:
        raise InvalidImageError(f"OME-Zarr channel count ({size_c}) exceeds the {_MAX_CHANNELS}-channel limit.")
    default_min, default_max = _dtype_default_range(dtype)
    raw_channels = omero.get("channels") if omero is not None else None
    if raw_channels is None or (isinstance(raw_channels, list) and not raw_channels):
        return [
            OmeChannelInfo(
                index=index,
                name=f"Channel {index}",
                color=None,
                window=OmeIntensityWindow(min=default_min, max=default_max, start=default_min, end=default_max),
            )
            for index in range(size_c)
        ]
    if not isinstance(raw_channels, list) or not all(isinstance(ch, dict) for ch in raw_channels):
        raise InvalidImageError("OME-Zarr omero.channels must be a list of objects.")
    if len(raw_channels) != size_c:
        raise InvalidImageError("OME-Zarr channel count does not match SizeC.")

    channels: list[OmeChannelInfo] = []
    for index, channel in enumerate(raw_channels):
        label = channel.get("label")
        if label is not None and not isinstance(label, str):
            raise InvalidImageError("OME-Zarr channel label must be a string.")
        channels.append(
            OmeChannelInfo(
                index=index,
                name=label if label else f"Channel {index}",
                color=_parse_omero_color(channel.get("color")),
                window=_parse_omero_window(channel.get("window"), default_min, default_max),
            )
        )
    return channels


def _open_pyramid_levels(
    store: LocalStore,
    store_root: Path,
    datasets: list[dict[str, Any]],
    axes: tuple[str, ...],
    zarr_format: int,
) -> tuple[list[zarr.Array], list[OmePyramidLevel], dict[str, int], np.dtype, str]:
    """Open and validate every resolution level declared by an NGFF multiscale."""
    arrays: list[zarr.Array] = []
    pyramid_levels: list[OmePyramidLevel] = []
    base_sizes: dict[str, int] = {}
    base_dtype: np.dtype | None = None
    pixel_type = ""

    for level_index, dataset in enumerate(datasets):
        dataset_path = _validate_dataset_path(store_root, dataset.get("path"), zarr_format)
        array = zarr.open_array(store, path=dataset_path, mode="r")
        if array.ndim != len(axes):
            raise InvalidImageError(
                f"OME-Zarr dataset {dataset_path!r} rank ({array.ndim}) does not match axes ({len(axes)})."
            )
        if any(dim <= 0 for dim in array.shape):
            raise InvalidImageError(f"OME-Zarr dataset {dataset_path!r} has non-positive dimensions.")
        normalized_dtype = array.dtype.newbyteorder("=")
        level_pixel_type = _DTYPE_TO_OME_PIXEL_TYPE.get(str(normalized_dtype))
        if level_pixel_type is None:
            raise InvalidImageError(f"Unsupported OME-Zarr pixel dtype: {array.dtype}.")

        level_sizes = dict(zip(axes, array.shape))
        if level_index == 0:
            base_dtype = normalized_dtype
            pixel_type = level_pixel_type
            base_sizes = {axis: level_sizes.get(axis, 1) for axis in "XYCZT"}
        elif normalized_dtype != base_dtype:
            raise InvalidImageError("OME-Zarr pyramid levels must share the same pixel dtype.")
        elif level_sizes.get("C", 1) != base_sizes["C"] or level_sizes.get("T", 1) != base_sizes["T"]:
            raise InvalidImageError("OME-Zarr pyramid levels must preserve C and T dimensions.")

        arrays.append(array)
        pyramid_levels.append(
            OmePyramidLevel(
                level=level_index,
                width=level_sizes["X"],
                height=level_sizes["Y"],
                scale=[base_sizes[axis] / level_sizes.get(axis, 1) for axis in "XYCZT"],
            )
        )

    if base_dtype is None:
        raise InvalidImageError("OME-Zarr multiscale does not declare any datasets.")
    return arrays, pyramid_levels, base_sizes, base_dtype, pixel_type


class OmeZarrReader:
    """Identify and open directory-backed OME-Zarr (NGFF v0.4 and v0.5) stores."""

    def __init__(self, *, max_segment_bytes: int | None = None) -> None:
        self._max_segment_bytes = max_segment_bytes

    def probe(self, storage: MediaStorage) -> bool:
        """Identify OME-Zarr by its NGFF group metadata, not its filename."""
        try:
            store_root, metadata_file = _locate_store_and_metadata(storage)
            _parse_ngff_document(store_root, metadata_file)
            return True
        except (OSError, ValueError, TypeError, KeyError, InvalidImageError):
            return False

    def open(self, storage: MediaStorage, series: int = 0) -> "OmeZarrImageHandle":
        """Open series zero of an OME-Zarr store, translating invalid stores to InvalidImageError.

        Raises:
            ValueError: If a non-default series is requested.
            InvalidImageError: If the store or its NGFF metadata is invalid.
        """
        if series != 0:
            raise ValueError("Only OME series 0 is supported.")
        store: LocalStore | None = None
        try:
            store_root, metadata_file = _locate_store_and_metadata(storage)
            zarr_format, raw_text, multiscales, omero = _parse_ngff_document(store_root, metadata_file)
            multiscale = multiscales[0]
            axes = _parse_axes(multiscale)
            datasets = multiscale.get("datasets")
            if not isinstance(datasets, list) or not datasets or not all(isinstance(d, dict) for d in datasets):
                raise InvalidImageError("OME-Zarr multiscale does not declare any datasets.")

            store = LocalStore(store_root, read_only=True)
            arrays, pyramid_levels, base_sizes, base_dtype, pixel_type = _open_pyramid_levels(
                store, store_root, datasets, axes, zarr_format
            )
            axis_order = "".join(axes)
            dimension_order = axis_order if "C" in axes else f"C{axis_order}"
            info = OmeImageInfo(
                size_x=base_sizes["X"],
                size_y=base_sizes["Y"],
                size_c=base_sizes["C"],
                size_z=base_sizes["Z"],
                size_t=base_sizes["T"],
                dimension_order=dimension_order,
                pixel_type=pixel_type,
                container_format="ome_zarr",
                series_index=0,
                is_big_tiff=False,
                channels=_parse_omero_channels(omero, base_dtype, base_sizes["C"]),
                pyramid_levels=pyramid_levels,
                raw_metadata=raw_text,
            )
            return OmeZarrImageHandle(
                store=store,
                arrays=tuple(arrays),
                axes=axes,
                info=info,
                max_segment_bytes=self._max_segment_bytes,
            )
        except InvalidImageError:
            if store is not None:
                store.close()
            raise
        except Exception as error:
            if store is not None:
                store.close()
            raise InvalidImageError(f"Cannot open OME-Zarr: {error}") from error


def _physical_segment_bytes(array: zarr.Array) -> int:
    """Return the uncompressed byte size of one physical Zarr chunk or shard."""
    try:
        segment_shape = array.shards if array.shards is not None else array.chunks
    except NotImplementedError:
        segment_shape = tuple(max(axis_sizes, default=0) for axis_sizes in array.write_chunk_sizes)
    return prod(segment_shape) * array.dtype.itemsize


class OmeZarrImageHandle:
    """Own an open OME-Zarr LocalStore and decode only requested regions and chunks.

    Handles are scoped to one caller and are not intended for concurrent reads.
    """

    def __init__(
        self,
        *,
        store: LocalStore,
        arrays: tuple[zarr.Array, ...],
        axes: tuple[str, ...],
        info: OmeImageInfo,
        max_segment_bytes: int | None = None,
    ) -> None:
        self._store = store
        self._arrays = arrays
        self._axes = axes
        self.info = info
        self._max_segment_bytes = max_segment_bytes
        self._closed = False

    def channels_share_chunks(self, level: int) -> bool:
        """Return whether Zarr chunks span multiple channels."""
        try:
            return "C" in self._axes and self._arrays[level].chunks[self._axes.index("C")] > 1
        except NotImplementedError:
            return False

    def chunk_height(self, level: int = 0) -> int | None:
        """Return the Zarr Y chunk height in rows for the given pyramid level, if known."""
        if self._closed or not 0 <= level < len(self._arrays):
            return None
        try:
            y_chunk = int(self._arrays[level].chunks[self._axes.index("Y")])
        except NotImplementedError:
            return None
        return y_chunk if y_chunk > 0 else None

    def _validate_selection(
        self,
        *,
        level: int,
        z: int,
        t: int,
        channels: Sequence[int] | None,
        region: Region | None,
    ) -> tuple[zarr.Array, dict[str, int], Region, list[int]]:
        """Validate coordinates, channels, and level-local crop bounds."""
        if self._closed:
            raise ValueError("The OME-Zarr handle is closed.")
        if not 0 <= level < len(self._arrays) or not 0 <= z < self.info.size_z or not 0 <= t < self.info.size_t:
            raise ValueError("OME level, z or t selection is out of range.")
        selected = list(range(self.info.size_c)) if channels is None else list(channels)
        if any(not 0 <= channel < self.info.size_c for channel in selected):
            raise ValueError("OME channel selection is out of range.")
        array = self._arrays[level]
        level_sizes = dict(zip(self._axes, array.shape))
        crop = region or Region(x=0, y=0, width=level_sizes["X"], height=level_sizes["Y"])
        if crop.x + crop.width > level_sizes["X"] or crop.y + crop.height > level_sizes["Y"]:
            raise ValueError("OME region extends beyond the selected pyramid level.")
        return array, level_sizes, crop, selected

    def read_region(
        self,
        *,
        level: int = 0,
        region: Region | None = None,
        z: int = 0,
        t: int = 0,
        channels: Sequence[int] | None = None,
        output_size: tuple[int, int] | None = None,
        output_region: Region | None = None,
    ) -> np.ndarray:
        """Return a level-local region as (C, H, W) in the requested channel order.

        Raises:
            ValueError: If the handle is closed or a selection is out of bounds.
            InvalidImageError: If the requested Zarr chunks cannot be decoded or exceed limits.
        """
        array, level_sizes, crop, selected = self._validate_selection(
            level=level, z=z, t=t, channels=channels, region=region
        )
        coordinates = sample_coordinates(crop, output_size, output_region)
        width, height = output_size or (crop.width, crop.height)
        if output_region is not None:
            width, height = output_region.width, output_region.height
        if not selected:
            return np.zeros((0, height, width), dtype=array.dtype)

        max_segment_bytes = self._max_segment_bytes if self._max_segment_bytes is not None else _MAX_SEGMENT_BYTES
        decoded_segment_bytes = _physical_segment_bytes(array)
        if decoded_segment_bytes > max_segment_bytes:
            raise InvalidImageError(f"OME-Zarr segment exceeds the {max_segment_bytes}-byte read/decode limit.")

        unique_channels = list(dict.fromkeys(selected))
        level_z = level_sizes.get("Z", 1)
        level_z_index = z if level_z == self.info.size_z else min(level_z - 1, (z * level_z) // self.info.size_z)

        axis_indices: dict[str, int | slice | NDArray[np.intp]] = {
            "X": slice(crop.x, crop.x + crop.width) if coordinates is None else coordinates[0],
            "Y": slice(crop.y, crop.y + crop.height) if coordinates is None else coordinates[1],
            "Z": level_z_index,
            "T": t,
            "C": np.asarray(unique_channels, dtype=np.intp),
        }
        selection = tuple(axis_indices[axis] for axis in self._axes)
        try:
            pixels = np.asarray(array.get_orthogonal_selection(selection))
        except Exception as error:
            raise InvalidImageError(f"Cannot read OME-Zarr pixels: {error}") from error

        kept_axes = [axis for axis in self._axes if axis in ("C", "Y", "X")]
        if "C" not in kept_axes:
            pixels = pixels[np.newaxis]
            kept_axes.insert(0, "C")
        pixels = pixels.transpose(*(kept_axes.index(axis) for axis in ("C", "Y", "X")))

        if len(unique_channels) == len(selected):
            return np.ascontiguousarray(pixels)
        channel_positions = {channel: pos for pos, channel in enumerate(unique_channels)}
        return np.ascontiguousarray(pixels[[channel_positions[channel] for channel in selected]])

    def close(self) -> None:
        """Close the underlying LocalStore."""
        if not self._closed:
            self._store.close()
            self._closed = True

    def __enter__(self) -> "OmeZarrImageHandle":
        if self._closed:
            raise ValueError("The OME-Zarr handle is closed.")
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
