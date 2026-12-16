# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from io import BytesIO
from typing import Literal
from uuid import UUID

import numpy as np
from PIL import Image

from app.models import MediaStorage, OmeImageInfo, Region
from app.models.ome import OmeChannelSetting, OmeChannelSettings, OmeChannelView, OmeImageMetadata
from app.repositories.ome_channel_view_repo import OmeChannelViewRepository
from app.services.base import InvalidImageError, ResourceNotFoundError, ResourceType
from app.services.media_service import MediaService
from app.services.ome.cache import OmeRenderCache, PlaneCacheKey
from app.services.ome.png import iter_png_chunks
from app.services.ome.projection import (
    PROJECTION_MAX_STRIP_HEIGHT,
    PROJECTION_STRIP_PIXELS,
    channel_intensity_range,
    window_channel,
)
from app.services.ome.protocols import OmeImageHandle
from app.services.ome.registry import OmeReaderRegistry, UnsupportedOmeStorageError
from app.utils.images import crop_to_thumbnail

RenderFormat = Literal["png", "jpeg"]

# 12 saturated HSV hues in 120°-spaced triads (primaries, secondaries, tertiaries)
# for additive compositing; channels 0-2 stay R/G/B so plain RGB OME-TIFFs render faithfully.
_DEFAULT_COLORS: tuple[str, ...] = (
    "#FF0000",  # Red
    "#00FF00",  # Green
    "#0000FF",  # Blue
    "#00FFFF",  # Cyan
    "#FF00FF",  # Magenta
    "#FFFF00",  # Yellow
    "#FF8000",  # Orange
    "#00FF80",  # Spring green
    "#8000FF",  # Violet
    "#0080FF",  # Azure
    "#FF0080",  # Rose
    "#80FF00",  # Lime
)
_RENDER_VERSION: int = 3
_RENDER_MEMORY_BUDGET_BYTES: int = 384 * 1024 * 1024
# Near-limit float64 TIFF chunks need headroom beyond just encoded + decoded bytes.
_RENDER_DECODE_RESERVE_BYTES: int = 256 * 1024 * 1024
# Float32 compositing + scanline/strip working headroom per output pixel.
_RENDER_BASE_BYTES_PER_PIXEL: int = 64
_RENDER_SOURCE_BYTES_PER_PIXEL: int = 16
# Buffered JPEG holds a full uint8 RGB plane (3 B/px) plus conservative encoded output (1 B/px).
_JPEG_BUFFER_BYTES_PER_PIXEL: int = 4
# Upper bound on single-render output area (64 MiPx, e.g. 8192x8192) to prevent giant HTTP streams.
_MAX_STREAMING_RENDER_PIXELS: int = 8192 * 8192
_DISPLAY_PNG_COMPRESS_LEVEL: int = 1
_PREVIEW_JPEG_QUALITY: int = 85

_OME_PIXEL_ITEMSIZES: dict[str, int] = {
    "bit": 1,
    "int8": 1,
    "uint8": 1,
    "int16": 2,
    "uint16": 2,
    "int32": 4,
    "uint32": 4,
    "float": 4,
    "double": 8,
    "complex": 8,
    "double-complex": 16,
}


class InvalidChannelViewError(ValueError):
    """A channel view references channels outside the image."""


class InvalidRenderSelectionError(ValueError):
    """A render selection is out of bounds or exceeds the working-memory budget."""


def parse_channel_override(value: str) -> OmeChannelSettings:
    """Parse Geti's zero-based channel syntax; an empty override hides every channel."""
    try:
        settings = []
        for entry in value.split(",") if value else []:
            channel, window_color = entry.split("|")
            window, color = window_color.split("$")
            minimum, maximum = window.split(":")
            settings.append(
                OmeChannelSetting(
                    channel=int(channel),
                    color=f"#{color}",
                    window_min=float(minimum),
                    window_max=float(maximum),
                )
            )
        return OmeChannelSettings(settings=settings)
    except ValueError as error:
        raise InvalidChannelViewError("Malformed channel override.") from error


def composite_channels(pixels: np.ndarray, settings: list[OmeChannelSetting]) -> np.ndarray:
    """Additively composite CHW pixels, in setting order, into clipped uint8 RGB."""
    if pixels.ndim != 3 or pixels.shape[0] != len(settings):
        raise InvalidImageError("Pixel channels do not match display settings.")
    if np.iscomplexobj(pixels):
        raise InvalidImageError("Complex OME pixels cannot be rendered.")
    channels = [(plane, setting) for plane, setting in zip(pixels, settings) if setting.enabled]
    return _composite_channel_planes(channels, (pixels.shape[1], pixels.shape[2]))


def _composite_channel_planes(
    channels: list[tuple[np.ndarray, OmeChannelSetting]],
    shape: tuple[int, int],
) -> np.ndarray:
    """Composite enabled channels directly into uint8 RGB when no color mixing is needed."""
    colors = tuple(setting.color for _, setting in channels)
    if colors == ("#FFFFFF",):
        plane, setting = channels[0]
        intensity = window_channel(plane, setting.window_min, setting.window_max)
        return np.repeat(intensity[..., np.newaxis], 3, axis=2)
    if colors == ("#FF0000", "#00FF00", "#0000FF"):
        rgb = np.empty((*shape, 3), dtype=np.uint8)
        for index, (plane, setting) in enumerate(channels):
            rgb[..., index] = window_channel(plane, setting.window_min, setting.window_max)
        return rgb

    output = np.zeros((*shape, 3), dtype=np.float32)
    for plane, setting in channels:
        color = np.array(
            [int(setting.color[index : index + 2], 16) for index in (1, 3, 5)],
            dtype=np.float32,
        ) / np.float32(255.0)
        intensity = window_channel(plane, setting.window_min, setting.window_max)
        output += intensity[..., np.newaxis] * color
    np.clip(output, 0.0, 255.0, out=output)
    return output.astype(np.uint8)


@dataclass(frozen=True)
class OmeRender:
    """A resolved render, allowing HTTP revalidation before full-plane rendering."""

    etag: str
    storage: MediaStorage
    info: OmeImageMetadata
    settings: OmeChannelSettings
    z: int
    t: int
    level: int
    output_size: tuple[int, int] | None
    media_id: UUID | None = None
    source_version: str | None = None
    output_format: RenderFormat = "png"
    region: Region | None = None
    project_id: UUID | None = None


class OmeRenderingService:
    """Resolve display views and render planes in memory independently of training."""

    def __init__(
        self,
        media_service: MediaService,
        *,
        cache: OmeRenderCache | None = None,
        max_segment_bytes: int | None = None,
    ) -> None:
        self.media_service = media_service
        self.registry = OmeReaderRegistry(max_segment_bytes=max_segment_bytes)
        self.cache = cache

    def _repository(self, project_id: UUID) -> OmeChannelViewRepository:
        return OmeChannelViewRepository(str(project_id), self.media_service.db_session)

    def _open_image(self, storage: MediaStorage) -> OmeImageHandle:
        try:
            return self.registry.get_reader(storage).open(storage)
        except UnsupportedOmeStorageError as error:
            raise InvalidImageError("The OME image payload is no longer readable.") from error

    def _acquire_handle(
        self, storage: MediaStorage, source_version: str | None = None
    ) -> AbstractContextManager[OmeImageHandle]:
        if self.cache is not None and source_version is not None:
            return self.cache.acquire_handle(storage, source_version, self._open_image)
        return self._open_image(storage)

    def _context(self, project_id: UUID, media_id: UUID) -> tuple[OmeImageMetadata, MediaStorage, str]:
        info, storage = self.media_service.get_ome_render_source(project_id, media_id)
        if not storage.effective_path.is_file():
            raise ResourceNotFoundError(ResourceType.MEDIA, str(media_id), "OME image payload was not found.")
        if storage.is_directory:
            if info.container_format == "ome_zarr" and len(info.files) > 256:
                zarr_meta_names = {"zarr.json", ".zattrs", ".zgroup", ".zarray"}
                meta_paths = {storage.root, storage.effective_path}
                for rel in info.files:
                    if rel.rsplit("/", 1)[-1] in zarr_meta_names:
                        meta_paths.add(storage.root / rel)
                files = sorted(meta_paths)
            else:
                files = sorted(path for path in storage.root.rglob("*") if path.is_file())
        else:
            files = [storage.root]
        versions = []
        for path in files:
            try:
                stat = path.stat()
            except FileNotFoundError as error:
                raise ResourceNotFoundError(
                    ResourceType.MEDIA, str(media_id), "OME image payload was not found."
                ) from error
            versions.append(
                (
                    path.relative_to(storage.root).as_posix() if storage.is_directory else "",
                    stat.st_size,
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                )
            )
        version = hashlib.sha256(json.dumps(versions).encode()).hexdigest()
        return info, storage, version

    @staticmethod
    def _validate_settings(settings: OmeChannelSettings, info: OmeImageInfo) -> None:
        if any(setting.channel >= info.size_c for setting in settings.settings):
            raise InvalidChannelViewError("Display channel index is outside SizeC.")

    def get_channel_view(self, project_id: UUID, media_id: UUID) -> OmeChannelView:
        """Return the saved view or stable, bounded percentile-based defaults."""
        info, storage, version = self._context(project_id, media_id)
        return self._get_channel_view(project_id, media_id, info, storage, source_version=version)

    def _get_channel_view(
        self,
        project_id: UUID,
        media_id: UUID,
        info: OmeImageInfo,
        storage: MediaStorage,
        *,
        source_version: str | None = None,
    ) -> OmeChannelView:
        row = self._repository(project_id).get_by_id(str(media_id))
        if row is not None:
            return OmeChannelView(settings=row.settings, is_default=False)
        return self._default_view(
            info, storage, project_id=project_id, media_id=media_id, source_version=source_version
        )

    def _default_view(
        self,
        info: OmeImageInfo,
        storage: MediaStorage,
        *,
        project_id: UUID | None = None,
        media_id: UUID | None = None,
        source_version: str | None = None,
    ) -> OmeChannelView:
        """Compute display-only defaults without persisting them.

        Enable up to the first three channels, using 1st/99th-percentile windows
        from a sample with a maximum side of 256 pixels at mid-Z/mid-T of the lowest
        resolution level. Constant/non-finite samples and disabled channels use
        declared or dtype intensity ranges. Prefer metadata colors; otherwise use
        white for a single-channel image or cycle through the deterministic default
        channel palette (starting with RGB).
        """
        if self.cache is not None and media_id is not None and source_version is not None:
            cached = self.cache.get_default_view(media_id, source_version)
            if cached is not None:
                return cached
        level = len(info.pyramid_levels) - 1 if info.pyramid_levels else 0
        width, height = self._level_size(info, level)
        scale = min(1.0, 256 / max(width, height))
        channels = list(range(min(3, info.size_c)))
        with self._acquire_handle(storage, source_version) as handle:
            pixels = handle.read_region(
                level=level,
                z=info.size_z // 2,
                t=info.size_t // 2,
                channels=channels,
                output_size=(max(1, round(width * scale)), max(1, round(height * scale))),
            )
        if np.iscomplexobj(pixels):
            raise InvalidImageError("Complex OME pixels cannot be rendered.")
        settings = []
        for index in range(info.size_c):
            minimum, maximum = channel_intensity_range(pixels.dtype, info, index)
            if index < len(channels):
                sample = pixels[index][np.isfinite(pixels[index])]
                if sample.size:
                    low, high = np.percentile(sample, (1, 99))
                    if low < high:
                        minimum, maximum = float(low), float(high)
            metadata = next((channel for channel in info.channels if channel.index == index), None)
            color = (
                metadata.color
                if metadata is not None and metadata.color is not None
                else ("#FFFFFF" if info.size_c == 1 else _DEFAULT_COLORS[index % len(_DEFAULT_COLORS)])
            )
            settings.append(
                OmeChannelSetting(
                    channel=index,
                    color=color,
                    enabled=index < len(channels),
                    window_min=minimum,
                    window_max=maximum,
                )
            )
        view = OmeChannelView(settings=settings, is_default=True)
        if self.cache is not None and media_id is not None and source_version is not None:
            self.cache.put_default_view(media_id, source_version, view, project_id=project_id)
        return view

    def set_channel_view(self, project_id: UUID, media_id: UUID, settings: OmeChannelSettings) -> OmeChannelView:
        """Replace only the mutable display view; structural metadata is never rewritten."""
        info = self.media_service.get_ome_image_info(project_id, media_id)
        self._validate_settings(settings, info)
        self._repository(project_id).save(str(media_id), [item.model_dump(mode="json") for item in settings.settings])
        return OmeChannelView(settings=settings.settings, is_default=False)

    def reset_channel_view(self, project_id: UUID, media_id: UUID) -> OmeChannelView:
        """Delete any saved display view and return recomputed server defaults."""
        info, storage, version = self._context(project_id, media_id)
        self._repository(project_id).delete(str(media_id))
        return self._default_view(info, storage, project_id=project_id, media_id=media_id, source_version=version)

    @staticmethod
    def _level_size(info: OmeImageInfo, level: int) -> tuple[int, int]:
        if not 0 <= level < max(1, len(info.pyramid_levels)):
            raise InvalidRenderSelectionError("OME pyramid level is out of range.")
        if not info.pyramid_levels:
            return info.size_x, info.size_y
        dimensions = info.pyramid_levels[level]
        return dimensions.width, dimensions.height

    @staticmethod
    def _render_strip_height(
        output_size: tuple[int, int],
        channel_count: int,
        *,
        output_format: RenderFormat = "png",
    ) -> int:
        """Budget decoding, output buffering (JPEG only), and bounded strip compositing in 384 MiB."""
        width, height = output_size
        if min(width, height) <= 0:
            raise InvalidRenderSelectionError("OME output dimensions must be positive.")
        if width * height > _MAX_STREAMING_RENDER_PIXELS:
            raise InvalidRenderSelectionError(
                f"OME render exceeds the {_RENDER_MEMORY_BUDGET_BYTES // (1024 * 1024)} MiB "
                f"estimated working-memory budget ({width}x{height}, {channel_count} enabled channels). "
                "Use a smaller max_size, a lower-resolution pyramid level, or a region (x, y, w, h)."
            )
        available_bytes = _RENDER_MEMORY_BUDGET_BYTES - _RENDER_DECODE_RESERVE_BYTES
        if output_format == "jpeg":
            if max(width, height) > 65500:  # libjpeg's JPEG_MAX_DIMENSION
                raise InvalidRenderSelectionError(
                    "OME JPEG dimensions cannot exceed 65500 pixels per side. Use a smaller max_size or format=png."
                )
            available_bytes -= _JPEG_BUFFER_BYTES_PER_PIXEL * width * height
        row_bytes = width * (_RENDER_BASE_BYTES_PER_PIXEL + channel_count * _RENDER_SOURCE_BYTES_PER_PIXEL)
        strip_height = min(
            height, PROJECTION_MAX_STRIP_HEIGHT, max(1, PROJECTION_STRIP_PIXELS // width), available_bytes // row_bytes
        )
        if strip_height < 1:
            raise InvalidRenderSelectionError(
                f"OME render exceeds the {_RENDER_MEMORY_BUDGET_BYTES // (1024 * 1024)} MiB "
                f"estimated working-memory budget ({width}x{height}, {channel_count} enabled channels). "
                "Use a smaller max_size, a lower-resolution pyramid level, or a region (x, y, w, h)."
            )
        return strip_height

    @staticmethod
    def _align_strip_height(
        strip_height: int,
        total_height: int,
        chunk_height: int | None,
        *,
        downsampled: bool,
    ) -> int:
        """Align native-resolution strip height to the TIFF tile/strip height to avoid repeated decodes."""
        if downsampled or chunk_height is None or chunk_height <= 0 or strip_height >= total_height:
            return strip_height
        if chunk_height <= strip_height:
            return (strip_height // chunk_height) * chunk_height
        # Only split a larger chunk on an exact divisor that reduces total chunk decodes
        # compared to unaligned reads (1 / candidate <= 1 / strip_height + 1 / chunk_height).
        min_aligned = (strip_height * chunk_height + strip_height + chunk_height - 1) // (strip_height + chunk_height)
        for candidate in range(strip_height, min_aligned - 1, -1):
            if chunk_height % candidate == 0:
                return candidate
        return strip_height

    @staticmethod
    def _validate_render_budget(
        output_size: tuple[int, int],
        channel_count: int,
        *,
        output_format: RenderFormat = "png",
    ) -> None:
        """Reject outputs that cannot fit within the working-memory budget."""
        OmeRenderingService._render_strip_height(output_size, channel_count, output_format=output_format)

    @staticmethod
    def _selection_size(selection: OmeRender) -> tuple[int, int]:
        if selection.output_size is not None:
            return selection.output_size
        if selection.region is not None:
            return selection.region.width, selection.region.height
        return OmeRenderingService._level_size(selection.info, selection.level)

    def resolve_render(  # noqa: PLR0913
        self,
        project_id: UUID,
        media_id: UUID,
        *,
        z: int = 0,
        t: int = 0,
        level: int = 0,
        override: OmeChannelSettings | None = None,
        max_size: int | None = None,
        output_format: RenderFormat = "png",
        region: Region | None = None,
    ) -> OmeRender:
        """Resolve effective settings and a source-versioned, canonical ETag."""
        return self._resolve_render(
            project_id,
            media_id,
            self._context(project_id, media_id),
            z=z,
            t=t,
            level=level,
            override=override,
            max_size=max_size,
            output_format=output_format,
            region=region,
        )

    def _resolve_render(  # noqa: PLR0913
        self,
        project_id: UUID,
        media_id: UUID,
        context: tuple[OmeImageMetadata, MediaStorage, str],
        *,
        z: int,
        t: int,
        level: int,
        max_size: int | None,
        override: OmeChannelSettings | None = None,
        output_format: RenderFormat = "png",
        region: Region | None = None,
    ) -> OmeRender:
        info, storage, version = context
        level_width, level_height = self._level_size(info, level)
        if not 0 <= z < info.size_z or not 0 <= t < info.size_t:
            raise InvalidRenderSelectionError("OME z or t selection is out of range.")
        if max_size is not None and max_size <= 0:
            raise InvalidRenderSelectionError("OME max_size must be positive.")
        resolved_region: Region | None = None
        if region is not None:
            if region.x < 0 or region.y < 0 or region.width <= 0 or region.height <= 0:
                raise InvalidRenderSelectionError("OME render region coordinates must be valid.")
            if region.x + region.width > level_width or region.y + region.height > level_height:
                raise InvalidRenderSelectionError("OME render region extends beyond the selected pyramid level.")
            if not (region.x == 0 and region.y == 0 and region.width == level_width and region.height == level_height):
                resolved_region = region
        source_width = resolved_region.width if resolved_region is not None else level_width
        source_height = resolved_region.height if resolved_region is not None else level_height
        output_size = None
        if max_size is not None and max(source_width, source_height) > max_size:
            scale = max_size / max(source_width, source_height)
            output_size = max(1, round(source_width * scale)), max(1, round(source_height * scale))
        dimensions = output_size or (source_width, source_height)
        self._validate_render_budget(dimensions, 0, output_format=output_format)
        view = (
            override
            if override is not None
            else self._get_channel_view(project_id, media_id, info, storage, source_version=version)
        )
        self._validate_settings(view, info)
        settings = OmeChannelSettings(
            settings=sorted(
                (setting for setting in view.settings if setting.enabled), key=lambda setting: setting.channel
            )
        )
        self._validate_render_budget(dimensions, len(settings.settings), output_format=output_format)
        key = hashlib.sha256(
            json.dumps(
                {
                    "version": _RENDER_VERSION,
                    "source": version,
                    "media_id": str(media_id),
                    "z": z,
                    "t": t,
                    "level": level,
                    "settings": settings.model_dump(mode="json"),
                    "output_size": output_size,
                    "region": resolved_region.model_dump(mode="json") if resolved_region is not None else None,
                    "format": output_format,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        return OmeRender(
            etag=f'"{key}"',
            storage=storage,
            info=info,
            settings=settings,
            z=z,
            t=t,
            level=level,
            output_size=output_size,
            media_id=media_id,
            source_version=version,
            output_format=output_format,
            region=resolved_region,
            project_id=project_id,
        )

    @staticmethod
    def _effective_strip_height(
        handle: OmeImageHandle,
        selection: OmeRender,
        strip_height: int,
        height: int,
    ) -> int:
        chunk_fn = getattr(handle, "chunk_height", None)
        chunk_h = chunk_fn(selection.level) if callable(chunk_fn) else None
        return OmeRenderingService._align_strip_height(
            strip_height,
            height,
            chunk_h if isinstance(chunk_h, int) else None,
            downsampled=selection.output_size is not None,
        )

    @staticmethod
    def _read_strip(
        handle: OmeImageHandle,
        selection: OmeRender,
        channels: list[int],
        out_region: Region,
    ) -> np.ndarray:
        base_x = selection.region.x if selection.region is not None else 0
        base_y = selection.region.y if selection.region is not None else 0
        if selection.output_size is None:
            source_region = Region(x=base_x, y=base_y + out_region.y, width=out_region.width, height=out_region.height)
            pixels = handle.read_region(
                z=selection.z, t=selection.t, level=selection.level, channels=channels, region=source_region
            )
        elif selection.region is not None:
            pixels = handle.read_region(
                z=selection.z,
                t=selection.t,
                level=selection.level,
                channels=channels,
                region=selection.region,
                output_size=selection.output_size,
                output_region=out_region,
            )
        else:
            pixels = handle.read_region(
                z=selection.z,
                t=selection.t,
                level=selection.level,
                channels=channels,
                output_size=selection.output_size,
                output_region=out_region,
            )
        if pixels.shape != (len(channels), out_region.height, out_region.width):
            raise InvalidImageError("OME reader returned unexpected render region dimensions.")
        return pixels

    @classmethod
    def _render_regions(
        cls, handle: OmeImageHandle, selection: OmeRender, size: tuple[int, int], strip_height: int
    ) -> Iterator[tuple[Region, np.ndarray]]:
        width, height = size
        channels = [setting.channel for setting in selection.settings.settings]
        for y in range(0, height, strip_height):
            out_region = Region(x=0, y=y, width=width, height=min(strip_height, height - y))
            pixels = cls._read_strip(handle, selection, channels, out_region)
            rgb = composite_channels(pixels, selection.settings.settings)
            del pixels
            yield out_region, rgb
            del rgb

    def _render_regions_with_cached_handle(
        self, selection: OmeRender, size: tuple[int, int], strip_height: int
    ) -> Iterator[tuple[Region, np.ndarray]]:
        """Read each strip under the cached handle lock and release it before compositing and yielding."""
        width, height = size
        channels = [setting.channel for setting in selection.settings.settings]
        for y in range(0, height, strip_height):
            out_region = Region(x=0, y=y, width=width, height=min(strip_height, height - y))
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                pixels = self._read_strip(handle, selection, channels, out_region)
            rgb = composite_channels(pixels, selection.settings.settings)
            del pixels
            yield out_region, rgb
            del rgb

    def _load_cached_planes(self, selection: OmeRender, size: tuple[int, int]) -> dict[int, np.ndarray] | None:
        """Load per-channel raw 2D arrays from ``OmeRenderCache``, decoding only cache misses.

        Returns ``None`` when caching is disabled, a single channel exceeds the cache's
        per-entry byte cap, or the enabled channel set exceeds the pixel cache capacity or
        render working-memory allowance, signalling the caller to fall back to striped reading.
        """
        if self.cache is None or selection.media_id is None or selection.source_version is None:
            return None
        width, height = size
        channels = [setting.channel for setting in selection.settings.settings]
        if not channels:
            # Verify the source remains readable even when all channels are disabled.
            with self._acquire_handle(selection.storage, selection.source_version):
                return {}
        estimated_channel_bytes = width * height * _OME_PIXEL_ITEMSIZES.get(selection.info.pixel_type, 8)
        working_bytes = _RENDER_MEMORY_BUDGET_BYTES - _RENDER_DECODE_RESERVE_BYTES
        max_plane_set_bytes = min(self.cache.config.max_pixel_bytes, working_bytes)
        if (
            estimated_channel_bytes > self.cache.max_single_channel_bytes
            or estimated_channel_bytes * len(channels) > max_plane_set_bytes
        ):
            return None

        region_key = (
            (selection.region.x, selection.region.y, selection.region.width, selection.region.height)
            if selection.region is not None
            else None
        )
        plane_key = PlaneCacheKey(
            media_id=str(selection.media_id),
            source_version=selection.source_version,
            z=selection.z,
            t=selection.t,
            level=selection.level,
            output_size=selection.output_size,
            region=region_key,
            project_id=str(selection.project_id) if selection.project_id is not None else None,
        )
        planes = self.cache.get_channel_planes(plane_key, channels)
        missing = [channel for channel in channels if channel not in planes]
        if missing:
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                planes.update(self.cache.get_channel_planes(plane_key, missing))
                missing = [channel for channel in missing if channel not in planes]
                batch_size = 1
                if len(missing) > 1 and handle.channels_share_chunks(selection.level):
                    missing.sort()
                    spare_bytes = working_bytes - estimated_channel_bytes * len(channels)
                    batch_size = max(1, spare_bytes // estimated_channel_bytes)
                for start in range(0, len(missing), batch_size):
                    batch = missing[start : start + batch_size]
                    decoded = handle.read_region(
                        z=selection.z,
                        t=selection.t,
                        level=selection.level,
                        channels=batch,
                        region=selection.region,
                        output_size=selection.output_size,
                    )
                    if decoded.shape != (len(batch), height, width):
                        raise InvalidImageError("OME reader returned unexpected render region dimensions.")
                    for index, channel in enumerate(batch):
                        planes[channel] = self.cache.put_channel_plane(plane_key, channel, decoded[index], copy=False)
                    del decoded
        return planes

    @staticmethod
    def _iter_cached_regions(
        planes: dict[int, np.ndarray],
        settings: list[OmeChannelSetting],
        size: tuple[int, int],
        strip_height: int,
    ) -> Iterator[tuple[Region, np.ndarray]]:
        """Composite cached channel planes in bounded horizontal strips for streaming and L3 locality."""
        width, height = size
        channels = [(planes[setting.channel], setting) for setting in settings if setting.enabled]
        if any(np.iscomplexobj(plane) for plane, _ in channels):
            raise InvalidImageError("Complex OME pixels cannot be rendered.")
        for top in range(0, height, strip_height):
            rows = min(strip_height, height - top)
            strip = [(plane[top : top + rows], setting) for plane, setting in channels]
            rgb = _composite_channel_planes(strip, (rows, width))
            yield Region(x=0, y=top, width=width, height=rows), rgb

    def _composite_cached_plane(
        self, selection: OmeRender, size: tuple[int, int], strip_height: int | None = None
    ) -> np.ndarray | None:
        """Composite cached per-channel arrays into a single RGB image for JPEG/thumbnail encoding."""
        planes = self._load_cached_planes(selection, size)
        if planes is None:
            return None
        width, height = size
        if not planes:
            return np.zeros((height, width, 3), dtype=np.uint8)
        rows_per_strip = strip_height or min(height, PROJECTION_MAX_STRIP_HEIGHT)
        rgb = np.empty((height, width, 3), dtype=np.uint8)
        for region, strip in self._iter_cached_regions(planes, selection.settings.settings, size, rows_per_strip):
            rgb[region.y : region.y + region.height, region.x : region.x + region.width] = strip
        return rgb

    @staticmethod
    def _encode_jpeg(rgb: np.ndarray) -> bytes:
        with BytesIO() as buffer, Image.fromarray(rgb, mode="RGB") as image:
            image.save(buffer, format="JPEG", quality=_PREVIEW_JPEG_QUALITY)
            return buffer.getvalue()

    def stream_render(self, selection: OmeRender) -> Iterator[bytes]:
        """Stream encoded PNG chunks (or a JPEG payload) within the working-memory budget."""
        size = self._selection_size(selection)
        strip_height = self._render_strip_height(
            size, len(selection.settings.settings), output_format=selection.output_format
        )
        cached_planes = self._load_cached_planes(selection, size)
        if cached_planes is not None:
            if selection.output_format == "jpeg":
                width, height = size
                rgb = np.empty((height, width, 3), dtype=np.uint8)
                for region, strip in self._iter_cached_regions(
                    cached_planes, selection.settings.settings, size, strip_height
                ):
                    rgb[region.y : region.y + region.height, region.x : region.x + region.width] = strip
                yield self._encode_jpeg(rgb)
            else:
                yield from iter_png_chunks(
                    size,
                    3,
                    self._iter_cached_regions(cached_planes, selection.settings.settings, size, strip_height),
                    compress_level=_DISPLAY_PNG_COMPRESS_LEVEL,
                )
            return
        if selection.output_format == "jpeg":
            width, height = size
            rgb = np.empty((height, width, 3), dtype=np.uint8)
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                effective_strip = self._effective_strip_height(handle, selection, strip_height, height)
                for region, strip in self._render_regions(handle, selection, size, effective_strip):
                    rgb[region.y : region.y + region.height, region.x : region.x + region.width] = strip
            yield self._encode_jpeg(rgb)
            return
        use_cached_handle = (
            self.cache is not None
            and selection.source_version is not None
            and self.cache.config.max_handles > 0
            and self.cache.config.handle_ttl > 0
        )
        if use_cached_handle:
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                effective_strip = self._effective_strip_height(handle, selection, strip_height, size[1])
            yield from iter_png_chunks(
                size,
                3,
                self._render_regions_with_cached_handle(selection, size, effective_strip),
                compress_level=_DISPLAY_PNG_COMPRESS_LEVEL,
            )
            return
        with self._open_image(selection.storage) as handle:
            effective_strip = self._effective_strip_height(handle, selection, strip_height, size[1])
            yield from iter_png_chunks(
                size,
                3,
                self._render_regions(handle, selection, size, effective_strip),
                compress_level=_DISPLAY_PNG_COMPRESS_LEVEL,
            )

    def render(self, selection: OmeRender) -> bytes:
        """Composite bounded strips (or cached planes) and return encoded PNG/JPEG bytes."""
        return b"".join(self.stream_render(selection))

    def _render_rgb_array(self, selection: OmeRender) -> np.ndarray:
        """Composite a resolved display selection into an HWC uint8 RGB array."""
        size = self._selection_size(selection)
        width, height = size
        strip_height = self._render_strip_height(size, len(selection.settings.settings), output_format="jpeg")
        rgb = self._composite_cached_plane(selection, size)
        if rgb is not None:
            return rgb
        rgb = np.empty((height, width, 3), dtype=np.uint8)
        with self._acquire_handle(selection.storage, selection.source_version) as handle:
            for region, strip in self._render_regions(handle, selection, size, strip_height):
                rgb[region.y : region.y + region.height, region.x : region.x + region.width] = strip
        return rgb

    @staticmethod
    def _select_pyramid_level_for_target(info: OmeImageInfo, target_size: int) -> tuple[int, int | None]:
        """Select the coarsest pyramid level with longest side >= target_size.

        Whenever the selected level exceeds ``target_size``, caps ``max_size`` at
        ``target_size`` so rendered output never exceeds the downstream encoder target.
        """
        level = 0
        level_width, level_height = info.size_x, info.size_y
        for index, pyramid in enumerate(info.pyramid_levels):
            if max(pyramid.width, pyramid.height) >= target_size:
                level = index
                level_width, level_height = pyramid.width, pyramid.height
        max_size = target_size if max(level_width, level_height) > target_size else None
        return level, max_size

    def render_rgb_for_plane(
        self,
        project_id: UUID,
        media_id: UUID,
        *,
        z: int,
        t: int,
        target_size: int,
    ) -> tuple[np.ndarray, int, int]:
        """Render a display-view-aware RGB array bounded to ``target_size`` for encoders like SAM.

        Uses the coarsest pyramid level whose longest side is at least ``target_size`` and the
        user's current channel view (or cached default view). When the level-zero plane exceeds
        ``target_size``, the rendered output is clamped and aligned to the exact aspect-preserving
        ``target_size`` dimensions (matching SAM's ``ResizeLongestSide`` rounding) while returning
        level-zero ``(width, height)`` so prompt coordinates stay in level-zero pixel space.

        Returns:
            Tuple of ``(rgb_array, original_width, original_height)``.
        """
        if target_size <= 0:
            raise InvalidRenderSelectionError("OME target_size must be positive.")
        context = self._context(project_id, media_id)
        info = context[0]
        level, max_size = self._select_pyramid_level_for_target(info, target_size)
        selection = self._resolve_render(project_id, media_id, context, z=z, t=t, level=level, max_size=max_size)
        rgb = self._render_rgb_array(selection)
        if max(info.size_x, info.size_y) > target_size:
            scale = target_size / max(info.size_x, info.size_y)
            target_width = max(1, int(info.size_x * scale + 0.5))
            target_height = max(1, int(info.size_y * scale + 0.5))
            if rgb.shape[:2] != (target_height, target_width):
                with Image.fromarray(rgb, mode="RGB") as image:
                    rgb = np.array(
                        image.resize((target_width, target_height), Image.Resampling.BILINEAR),
                        dtype=np.uint8,
                    )
        return rgb, info.size_x, info.size_y

    def resolve_thumbnail(self, project_id: UUID, media_id: UUID, *, z: int, t: int) -> OmeRender:
        """Resolve effective display settings and ETag for a plane thumbnail."""
        context = self._context(project_id, media_id)
        level = max(0, len(context[0].pyramid_levels) - 1)
        return self._resolve_render(project_id, media_id, context, z=z, t=t, level=level, max_size=256)

    def render_thumbnail_from_selection(self, selection: OmeRender) -> bytes:
        """Composite a resolved thumbnail selection directly to JPEG without a PNG round-trip."""
        rgb = self._render_rgb_array(selection)
        with Image.fromarray(rgb, mode="RGB") as image, BytesIO() as buffer:
            thumbnail = crop_to_thumbnail(image=image, target_width=256, target_height=256)
            thumbnail.save(buffer, format="JPEG")
            return buffer.getvalue()

    def render_thumbnail(self, project_id: UUID, media_id: UUID, *, z: int, t: int) -> bytes:
        """Render a bounded, display-view-aware JPEG without registering or materializing a plane."""
        selection = self.resolve_thumbnail(project_id, media_id, z=z, t=t)
        return self.render_thumbnail_from_selection(selection)
