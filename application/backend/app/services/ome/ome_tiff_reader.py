# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections import OrderedDict
from collections.abc import Iterator, Sequence
from math import prod
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import numpy as np
import tifffile
import zarr
from defusedxml.ElementTree import fromstring, tostring
from numpy.typing import NDArray

from app.models import MediaStorage, OmeImageInfo, Region
from app.models.ome import OmeChannelInfo, OmeIntensityWindow, OmePyramidLevel
from app.services.base import InvalidImageError

from .sampling import sample_coordinates

if TYPE_CHECKING:
    # Type-only import; XML parsing uses defusedxml.
    from xml.etree.ElementTree import Element  # nosec B405

_MAX_SEGMENT_BYTES: int = 256 * 1024 * 1024
_MAX_OPEN_PAGE_STORES: int = 32


class _ClosableStore(Protocol):
    def close(self) -> None: ...


_OME_PIXEL_DTYPES: dict[str, str] = {
    "bit": "bool",
    "int8": "int8",
    "int16": "int16",
    "int32": "int32",
    "uint8": "uint8",
    "uint16": "uint16",
    "uint32": "uint32",
    "float": "float32",
    "double": "float64",
    "complex": "complex64",
    "double-complex": "complex128",
}


def _parse_pixels(xml: str | None) -> tuple[Element, Element]:
    """Validate OME-XML and locate the first image's pixel metadata."""
    if not xml:
        raise InvalidImageError("The TIFF does not contain OME-XML.")
    root = fromstring(xml)
    if root.tag.rsplit("}", 1)[-1] != "OME":
        raise InvalidImageError("Expected an OME metadata root.")
    image = root.find("{*}Image")
    pixels = image.find("{*}Pixels") if image is not None else None
    if pixels is None:
        raise InvalidImageError("OME metadata does not contain image pixels.")
    return root, pixels


def _resolve_storage_path(path: Path, storage: MediaStorage) -> Path:
    """Resolve symlinks and reject files outside the authorized media payload."""
    resolved = path.resolve()
    root = storage.root.resolve()
    if not (resolved.is_relative_to(root) if storage.is_directory else resolved == root):
        raise InvalidImageError("OME-TIFF file is outside media storage.")
    return resolved


def _iter_companion_filenames(metadata: Element) -> Iterator[str]:
    """Yield companion FileName attributes referenced by TiffData UUIDs other than metadata's own UUID."""
    current_uuid = metadata.get("UUID")
    for data in metadata.iter():
        # Match tifffile's suffix-based recognition, not just OME namespaces.
        if not data.tag.endswith("TiffData"):
            continue
        for uuid in data:
            if not uuid.tag.endswith("UUID"):
                continue
            if current_uuid is not None and uuid.text == current_uuid:
                continue
            if (filename := uuid.get("FileName")) is not None:
                yield filename


def _validate_companion_paths(path: Path, root: Element, storage: MediaStorage) -> None:
    """Validate all companion metadata before tifffile discovers any series.

    Directory-backed media may reference files within their resolved storage
    root. Single-file media may reference only themselves. Companion metadata
    is inspected without series discovery, including cyclic references and
    companions without Image/Pixels metadata. UUID self-references do not
    require their recorded filenames to match the current storage path.
    """
    pending = [(path, root)]
    visited = {path}
    while pending:
        current_path, metadata = pending.pop()
        for filename in _iter_companion_filenames(metadata):
            if not storage.is_directory:
                if (current_path.parent / filename).resolve() != path:
                    raise InvalidImageError(
                        "Multi-file OME-TIFF images cannot be uploaded individually. "
                        "Package all companion files in a .zip archive and upload the archive instead."
                    )
                continue
            companion = _resolve_storage_path(current_path.parent / filename, storage)
            if companion in visited:
                continue
            visited.add(companion)
            try:
                with tifffile.TiffFile(companion, _multifile=False) as tiff:
                    xml = tiff.ome_metadata
            except FileNotFoundError as error:
                raise InvalidImageError(f"Missing companion OME-TIFF file: '{filename}'.") from error
            if xml:
                pending.append((companion, fromstring(xml)))


def _parse_info(tiff: tifffile.TiffFile, xml: str | None, pixels: Element) -> OmeImageInfo:
    """Validate and parse series-zero metadata without decoding image pixels."""
    sizes = {axis: int(pixels.attrib[f"Size{axis}"]) for axis in "XYC"}
    sizes.update({axis: int(pixels.get(f"Size{axis}", "1")) for axis in "ZT"})
    pixel_type = pixels.attrib["Type"]
    dtype = _OME_PIXEL_DTYPES.get(pixel_type)
    if dtype is None:
        raise InvalidImageError(f"Unsupported OME pixel type: {pixel_type!r}.")
    series = tiff.series[0]
    if np.dtype(dtype) != series.dtype.newbyteorder("="):
        raise InvalidImageError(f"OME pixel type {pixel_type!r} does not match TIFF dtype {series.dtype}.")
    actual = dict(zip(series.axes, series.shape))
    for axis, size in sizes.items():
        stored = actual.get(axis, 1)
        if axis == "C":
            stored *= actual.get("S", 1)
        if stored != size:
            raise InvalidImageError(f"OME Size{axis} does not match the TIFF pixels.")
    if not {"X", "Y"}.issubset(actual):
        raise InvalidImageError("TIFF pixels must have X and Y axes.")
    return OmeImageInfo(
        size_x=sizes["X"],
        size_y=sizes["Y"],
        size_c=sizes["C"],
        size_z=sizes["Z"],
        size_t=sizes["T"],
        dimension_order=pixels.attrib["DimensionOrder"],
        pixel_type=pixel_type,
        is_big_tiff=tiff.is_bigtiff,
        raw_metadata=xml,
        channels=_parse_channels(pixels, series.dtype, sizes["C"]),
        pyramid_levels=[
            OmePyramidLevel(
                level=index,
                width=level.shape[level.axes.index("X")],
                height=level.shape[level.axes.index("Y")],
                scale=[sizes[axis] / level.shape[level.axes.index(axis)] if axis in "XY" else 1 for axis in "XYCZT"],
            )
            for index, level in enumerate(series.levels)
        ],
    )


def _parse_channels(pixels: Element, dtype: np.dtype, size_c: int) -> list[OmeChannelInfo]:
    """Expand logical channels (including RGB samples) and their declared ranges."""
    minimum, maximum = (0, 1)
    if np.issubdtype(dtype, np.integer):
        limits = np.iinfo(dtype)
        minimum, maximum = int(limits.min), int(limits.max)
        bits = int(pixels.get("SignificantBits", str(limits.bits)))
        if not 0 < bits <= limits.bits:
            raise InvalidImageError("Invalid OME SignificantBits.")
        if minimum == 0:
            maximum = (1 << bits) - 1
        else:
            minimum, maximum = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    channels: list[OmeChannelInfo] = []
    for channel in pixels.findall("{*}Channel"):
        for _ in range(int(channel.get("SamplesPerPixel", "1"))):
            color = f"#{(int(channel.attrib['Color']) & 0xFFFFFFFF) >> 8:06x}" if "Color" in channel.attrib else None
            emission_wavelength = (
                float(channel.attrib["EmissionWavelength"]) if "EmissionWavelength" in channel.attrib else None
            )
            emission_wavelength_unit = (
                channel.get("EmissionWavelengthUnit", "nm") if "EmissionWavelength" in channel.attrib else None
            )
            channels.append(
                OmeChannelInfo(
                    index=len(channels),
                    name=channel.get("Name", f"Channel {len(channels)}"),
                    color=color,
                    emission_wavelength=emission_wavelength,
                    emission_wavelength_unit=emission_wavelength_unit,
                    window=OmeIntensityWindow(min=minimum, max=maximum, start=minimum, end=maximum),
                )
            )
    if channels and len(channels) != size_c:
        raise InvalidImageError("OME channel count does not match SizeC.")
    return channels


class OmeTiffReader:
    """Identify and open single-file or directory-backed OME-TIFF images."""

    def __init__(self, *, max_segment_bytes: int | None = None) -> None:
        self._max_segment_bytes = max_segment_bytes

    def probe(self, storage: MediaStorage) -> bool:
        """Identify OME-TIFF by its contents, not its filename."""
        try:
            path = _resolve_storage_path(storage.effective_path, storage)
            with tifffile.TiffFile(path, _multifile=False) as tiff:
                return bool(tiff.is_ome)
        except (OSError, ValueError, IndexError, InvalidImageError):
            return False

    def open(self, storage: MediaStorage, series: int = 0) -> "OmeTiffImageHandle":
        """Open series zero, translating invalid containers to InvalidImageError.

        Raises:
            ValueError: If a non-default series is requested.
            InvalidImageError: If the file or its OME metadata is invalid.
        """
        if series != 0:
            raise ValueError("Only OME series 0 is supported.")
        tiff = None
        try:
            path = _resolve_storage_path(storage.effective_path, storage)
            tiff = tifffile.TiffFile(path)
            xml = tiff.ome_metadata
            root, pixels = _parse_pixels(xml)
            _validate_companion_paths(path, root, storage)
            if any(f"Size{axis}" not in pixels.attrib for axis in "ZT"):
                # tifffile requires these fields even for singleton dimensions.
                for axis in "ZT":
                    pixels.attrib.setdefault(f"Size{axis}", "1")
                tiff.close()
                tiff = tifffile.TiffFile(path, omexml=tostring(root, encoding="unicode"))
            return OmeTiffImageHandle(
                tiff,
                _parse_info(tiff, xml, pixels),
                max_segment_bytes=self._max_segment_bytes,
            )
        except InvalidImageError:
            if tiff is not None:
                tiff.close()
            raise
        except Exception as error:
            if tiff is not None:
                tiff.close()
            raise InvalidImageError(f"Cannot open OME-TIFF: {error}") from error


class OmeTiffImageHandle:
    """Own TIFF resources and decode only the requested planes and spatial segments.

    Handles are scoped to one caller and are not intended for concurrent reads.
    """

    def __init__(
        self,
        tiff: tifffile.TiffFile,
        info: OmeImageInfo,
        *,
        max_segment_bytes: int | None = None,
    ) -> None:
        self._tiff = tiff
        self.info = info
        self._max_segment_bytes = max_segment_bytes
        self._closed = False
        self._page_arrays: OrderedDict[tuple[int, int], tuple[_ClosableStore, zarr.Array]] = OrderedDict()

    def channels_share_chunks(self, level: int) -> bool:
        """Return whether samples are interleaved in each TIFF strip or tile."""
        page = self._tiff.series[0].levels[level].keyframe
        return page is not None and page.samplesperpixel > 1 and page.planarconfig == tifffile.PLANARCONFIG.CONTIG

    def chunk_height(self, level: int = 0) -> int | None:
        """Return the TIFF tile or strip height in rows for the given pyramid level, if known."""
        if self._closed:
            return None
        levels = self._tiff.series[0].levels
        if not 0 <= level < len(levels):
            return None
        keyframe = levels[level].keyframe
        if keyframe is None or "Y" not in keyframe.axes:
            return None
        y_chunk = int(keyframe.chunks[keyframe.axes.index("Y")])
        return y_chunk if y_chunk > 0 else None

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

        ``output_size=(width, height)`` downsamples on an evenly spaced nearest-pixel
        grid while decoding each intersecting strip or tile at most once per call.
        ``output_region`` selects a region of that global grid without changing its
        sampling coordinates, allowing bounded reads across downsampled strips.

        Raises:
            ValueError: If the handle is closed or a selection is out of bounds.
            InvalidImageError: If the requested TIFF pixels cannot be decoded.
        """
        if self._closed:
            raise ValueError("The OME-TIFF handle is closed.")
        levels = self._tiff.series[0].levels
        if not 0 <= level < len(levels) or not 0 <= z < self.info.size_z or not 0 <= t < self.info.size_t:
            raise ValueError("OME level, z or t selection is out of range.")
        selected = list(range(self.info.size_c)) if channels is None else list(channels)
        if any(not 0 <= channel < self.info.size_c for channel in selected):
            raise ValueError("OME channel selection is out of range.")
        image = levels[level]
        sizes = dict(zip(image.axes, image.shape))
        crop = region or Region(x=0, y=0, width=sizes["X"], height=sizes["Y"])
        if crop.x + crop.width > sizes["X"] or crop.y + crop.height > sizes["Y"]:
            raise ValueError("OME region extends beyond the selected pyramid level.")
        sample_coordinates_grid = sample_coordinates(crop, output_size, output_region)
        width, height = output_size or (crop.width, crop.height)
        if output_region is not None:
            width, height = output_region.width, output_region.height
        result = np.zeros((len(selected), height, width), dtype=image.dtype)
        if not selected:
            return result
        try:
            pages = self._group_channel_pages(image, level, sizes, z, t, selected)
            for page_key, (page, selections) in pages.items():
                self._read_page(page_key, page, crop, z, selections, result, sample_coordinates_grid)
        except Exception as error:
            raise InvalidImageError(f"Cannot read OME-TIFF pixels: {error}") from error
        return result

    def _group_channel_pages(
        self,
        image: tifffile.TiffPageSeries,
        level: int,
        sizes: dict[str, int],
        z: int,
        t: int,
        selected: list[int],
    ) -> dict[tuple[int, int], tuple[tifffile.TiffPage | tifffile.TiffFrame, list[tuple[int, int]]]]:
        """Group requested channels by underlying TIFF page to decode shared pages once."""
        pages: dict[tuple[int, int], tuple[tifffile.TiffPage | tifffile.TiffFrame, list[tuple[int, int]]]] = {}
        samples_per_page = sizes.get("S", 1)
        for index, channel in enumerate(selected):
            coordinates = {"Z": z, "T": t, "C": channel // samples_per_page, "S": channel % samples_per_page}
            page_index, page = self._get_page(image, coordinates)
            page_key = (level, page_index)
            if page_key not in pages:
                pages[page_key] = (page, [])
            pages[page_key][1].append((index, coordinates["S"]))
        return pages

    @staticmethod
    def _get_page(
        image: tifffile.TiffPageSeries, coordinates: dict[str, int]
    ) -> tuple[int, tifffile.TiffPage | tifffile.TiffFrame]:
        """Locate the page index and page for axis coordinates, excluding axes stored within each page."""
        first_page = image.keyframe
        if first_page is None:
            raise InvalidImageError("OME series has no TIFF keyframe.")
        outer_axes = image.axes[: len(image.axes) - len(first_page.axes)]
        page_index = 0
        for axis, size in zip(outer_axes, image.shape):
            page_index = page_index * size + coordinates.get(axis, 0)
        page = image.pages[page_index]
        if page is None:
            raise InvalidImageError("OME plane references a missing TIFF page.")
        return page_index, page

    def _get_page_array(self, page_key: tuple[int, int], page: tifffile.TiffPage | tifffile.TiffFrame) -> zarr.Array:
        """Return a cached Zarr array view over ``page`` to avoid re-creating stores per strip."""
        cached = self._page_arrays.get(page_key)
        if cached is not None:
            self._page_arrays.move_to_end(page_key)
            return cached[1]
        store = page.aszarr(maxworkers=1)
        try:
            array = zarr.open_array(store, mode="r")
        except Exception:
            store.close()
            raise
        while len(self._page_arrays) >= _MAX_OPEN_PAGE_STORES:
            _, (evicted_store, _) = self._page_arrays.popitem(last=False)
            evicted_store.close()
        self._page_arrays[page_key] = (store, array)
        return array

    def _read_page(
        self,
        page_key: tuple[int, int],
        page: tifffile.TiffPage | tifffile.TiffFrame,
        crop: Region,
        z: int,
        selections: Sequence[tuple[int, int]],
        output: np.ndarray,
        coordinates: tuple[NDArray[np.intp], NDArray[np.intp]] | None = None,
    ) -> None:
        """Read a bounded page selection through tifffile's Zarr adapter.

        Zarr handles strip/tile selection and sampling, including repeated samples.
        Reject pages with oversized encoded or decoded chunks before pixel access.
        """
        keyframe = page.keyframe
        if keyframe is None or keyframe.dtype is None:
            raise InvalidImageError("OME plane has no TIFF keyframe or pixel dtype.")
        max_segment_bytes = self._max_segment_bytes if self._max_segment_bytes is not None else _MAX_SEGMENT_BYTES
        decoded_bytes = prod(keyframe.chunks) * keyframe.dtype.itemsize
        if max(decoded_bytes, max(page.databytecounts, default=0)) > max_segment_bytes:
            raise InvalidImageError(f"OME-TIFF segment exceeds the {max_segment_bytes}-byte read/decode limit.")
        indices: dict[str, int | slice | NDArray[np.intp]] = {
            "X": slice(crop.x, crop.x + crop.width) if coordinates is None else coordinates[0],
            "Y": slice(crop.y, crop.y + crop.height) if coordinates is None else coordinates[1],
            "Z": z,
            "S": np.asarray([sample for _, sample in selections], dtype=np.intp),
        }
        selection = tuple(indices.get(axis, 0) for axis in keyframe.axes)
        if page.parent is self._tiff:
            array = self._get_page_array(page_key, page)
            pixels = np.asarray(array.get_orthogonal_selection(selection))
        else:
            # Companion TIFF pages manage their own FileHandle; close the Zarr store immediately
            # so multi-file companion sets never accumulate open file descriptors.
            with page.aszarr(maxworkers=1) as store:
                array = zarr.open_array(store, mode="r")
                pixels = np.asarray(array.get_orthogonal_selection(selection))
        axes = [axis for axis in keyframe.axes if axis in "SYX"]
        if "S" not in axes:
            pixels = pixels[np.newaxis]
            axes.insert(0, "S")
        pixels = pixels.transpose(*(axes.index(axis) for axis in "SYX"))
        output[[index for index, _ in selections]] = pixels

    def close(self) -> None:
        """Release all TIFF files and cached Zarr stores, including any opened companion files."""
        if not self._closed:
            for store, _ in self._page_arrays.values():
                store.close()
            self._page_arrays.clear()
            self._tiff.close()
            self._closed = True

    def __enter__(self) -> "OmeTiffImageHandle":
        if self._closed:
            raise ValueError("The OME-TIFF handle is closed.")
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
