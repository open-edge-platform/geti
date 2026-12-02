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
from app.services.ome.png import write_png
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

_DEFAULT_COLORS: tuple[str, ...] = ("#FF0000", "#00FF00", "#0000FF")
_RENDER_VERSION: int = 2
_RENDER_MEMORY_BUDGET_BYTES: int = 384 * 1024 * 1024
# Near-limit float64 TIFF chunks need headroom beyond just encoded + decoded bytes.
_RENDER_DECODE_RESERVE_BYTES: int = 256 * 1024 * 1024
_RENDER_BASE_BYTES_PER_PIXEL: int = 128
_RENDER_SOURCE_BYTES_PER_PIXEL: int = 32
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
    output = np.zeros((*pixels.shape[1:], 3), dtype=np.float32)
    for plane, setting in zip(pixels, settings):
        if setting.enabled:
            color = np.array(
                [int(setting.color[index : index + 2], 16) for index in (1, 3, 5)],
                dtype=np.float32,
            ) / np.float32(255.0)
            intensity = window_channel(plane, setting.window_min, setting.window_max)
            output += intensity[..., np.newaxis] * color
    np.clip(output, 0.0, 255.0, out=output)
    return output.astype(np.uint8)


def _composite_channel_planes(
    planes: dict[int, np.ndarray],
    settings: list[OmeChannelSetting],
    shape: tuple[int, int],
) -> np.ndarray:
    """Additively composite cached 2D channel arrays into clipped uint8 RGB in float32."""
    output = np.zeros((*shape, 3), dtype=np.float32)
    for setting in settings:
        if setting.enabled:
            plane = planes[setting.channel]
            if np.iscomplexobj(plane):
                raise InvalidImageError("Complex OME pixels cannot be rendered.")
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


class OmeRenderingService:
    """Resolve display views and render planes in memory independently of training."""

    def __init__(self, media_service: MediaService, *, cache: OmeRenderCache | None = None) -> None:
        self.media_service = media_service
        self.registry = OmeReaderRegistry()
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
        info = self.media_service.get_ome_image_info(project_id, media_id)
        media = self.media_service.get_media_by_id(project_id, media_id)
        storage = self.media_service.get_media_storage(project_id, media)
        if not storage.effective_path.is_file():
            raise ResourceNotFoundError(ResourceType.MEDIA, str(media_id), "OME image payload was not found.")
        files = (
            sorted(path for path in storage.root.rglob("*") if path.is_file())
            if storage.is_directory
            else [storage.root]
        )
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
        return self._default_view(info, storage, media_id=media_id, source_version=source_version)

    def _default_view(
        self,
        info: OmeImageInfo,
        storage: MediaStorage,
        *,
        media_id: UUID | None = None,
        source_version: str | None = None,
    ) -> OmeChannelView:
        """Compute display-only defaults without persisting them.

        Enable up to the first three channels, using 1st/99th-percentile windows
        from a sample with a maximum side of 256 pixels at mid-Z/mid-T of the lowest
        resolution level. Constant/non-finite samples and disabled channels use
        declared or dtype intensity ranges. Prefer metadata colors; otherwise use
        white for a single-channel image or RGB colors cyclically.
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
                else ("#FFFFFF" if info.size_c == 1 else _DEFAULT_COLORS[index % 3])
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
            self.cache.put_default_view(media_id, source_version, view)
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
        return self._default_view(info, storage, media_id=media_id, source_version=version)

    @staticmethod
    def _level_size(info: OmeImageInfo, level: int) -> tuple[int, int]:
        if not 0 <= level < max(1, len(info.pyramid_levels)):
            raise InvalidRenderSelectionError("OME pyramid level is out of range.")
        if not info.pyramid_levels:
            return info.size_x, info.size_y
        dimensions = info.pyramid_levels[level]
        return dimensions.width, dimensions.height

    @staticmethod
    def _render_strip_height(output_size: tuple[int, int], channel_count: int) -> int:
        """Budget decoding, two worst-case PNG buffers and bounded compositing in 384 MiB."""
        width, height = output_size
        if min(width, height) <= 0:
            raise InvalidRenderSelectionError("OME output dimensions must be positive.")
        raw_bytes = height * (3 * width + 1)
        # Allow deflate expansion and at most one IDAT chunk per row plus the flush.
        png_bytes = raw_bytes + raw_bytes // 1000 + 12 * height + 78
        available_bytes = _RENDER_MEMORY_BUDGET_BYTES - _RENDER_DECODE_RESERVE_BYTES - 2 * png_bytes
        row_bytes = width * (_RENDER_BASE_BYTES_PER_PIXEL + channel_count * _RENDER_SOURCE_BYTES_PER_PIXEL)
        strip_height = min(
            height, PROJECTION_MAX_STRIP_HEIGHT, PROJECTION_STRIP_PIXELS // width, available_bytes // row_bytes
        )
        if strip_height < 1:
            raise InvalidRenderSelectionError(
                f"OME render exceeds the {_RENDER_MEMORY_BUDGET_BYTES // (1024 * 1024)} MiB "
                f"estimated working-memory budget ({width}x{height}, {channel_count} enabled channels). "
                "Use a smaller max_size or a lower-resolution pyramid level."
            )
        return strip_height

    @staticmethod
    def _validate_render_budget(output_size: tuple[int, int], channel_count: int) -> None:
        """Reject outputs that cannot fit even one composited scanline and the PNG response."""
        OmeRenderingService._render_strip_height(output_size, channel_count)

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
    ) -> OmeRender:
        """Resolve effective settings and a source-versioned, canonical ETag."""
        info, storage, version = self._context(project_id, media_id)
        width, height = self._level_size(info, level)
        if not 0 <= z < info.size_z or not 0 <= t < info.size_t:
            raise InvalidRenderSelectionError("OME z or t selection is out of range.")
        if max_size is not None and max_size <= 0:
            raise InvalidRenderSelectionError("OME max_size must be positive.")
        output_size = None
        if max_size is not None and max(width, height) > max_size:
            scale = max_size / max(width, height)
            output_size = max(1, round(width * scale)), max(1, round(height * scale))
        dimensions = output_size or (width, height)
        self._validate_render_budget(dimensions, 0)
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
        self._validate_render_budget(dimensions, len(settings.settings))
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
        )

    @staticmethod
    def _render_regions(
        handle: OmeImageHandle, selection: OmeRender, size: tuple[int, int], strip_height: int
    ) -> Iterator[tuple[Region, np.ndarray]]:
        width, height = size
        channels = [setting.channel for setting in selection.settings.settings]
        for y in range(0, height, strip_height):
            region = Region(x=0, y=y, width=width, height=min(strip_height, height - y))
            if selection.output_size is None:
                pixels = handle.read_region(
                    z=selection.z, t=selection.t, level=selection.level, channels=channels, region=region
                )
            else:
                pixels = handle.read_region(
                    z=selection.z,
                    t=selection.t,
                    level=selection.level,
                    channels=channels,
                    output_size=selection.output_size,
                    output_region=region,
                )
            if pixels.shape != (len(channels), region.height, region.width):
                raise InvalidImageError("OME reader returned unexpected render region dimensions.")
            rgb = composite_channels(pixels, selection.settings.settings)
            del pixels
            yield region, rgb
            del rgb

    def _composite_cached_plane(self, selection: OmeRender, size: tuple[int, int]) -> np.ndarray | None:
        """Composite from cached per-channel planes, reading only missing channels from disk."""
        if self.cache is None or selection.media_id is None or selection.source_version is None:
            return None
        width, height = size
        channels = [setting.channel for setting in selection.settings.settings]
        if not channels:
            # Verify the source remains readable even when all channels are disabled.
            with self._acquire_handle(selection.storage, selection.source_version):
                return np.zeros((height, width, 3), dtype=np.uint8)
        estimated_channel_bytes = width * height * _OME_PIXEL_ITEMSIZES.get(selection.info.pixel_type, 8)
        if estimated_channel_bytes > self.cache.max_single_channel_bytes:
            return None

        plane_key = PlaneCacheKey(
            media_id=str(selection.media_id),
            source_version=selection.source_version,
            z=selection.z,
            t=selection.t,
            level=selection.level,
            output_size=selection.output_size,
        )
        planes = self.cache.get_channel_planes(plane_key, channels)
        missing = [channel for channel in channels if channel not in planes]
        if missing:
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                decoded = handle.read_region(
                    z=selection.z,
                    t=selection.t,
                    level=selection.level,
                    channels=missing,
                    output_size=selection.output_size,
                )
            if decoded.shape != (len(missing), height, width):
                raise InvalidImageError("OME reader returned unexpected render region dimensions.")
            for index, channel in enumerate(missing):
                plane = decoded[index]
                self.cache.put_channel_plane(plane_key, channel, plane)
                planes[channel] = plane
        return _composite_channel_planes(planes, selection.settings.settings, (height, width))

    def _encode_rgb(self, rgb: np.ndarray, size: tuple[int, int], output_format: RenderFormat) -> bytes:
        with BytesIO() as buffer:
            if output_format == "jpeg":
                with Image.fromarray(rgb, mode="RGB") as image:
                    image.save(buffer, format="JPEG", quality=_PREVIEW_JPEG_QUALITY)
            else:
                width, height = size
                write_png(
                    buffer,
                    size,
                    3,
                    [(Region(x=0, y=0, width=width, height=height), rgb)],
                    compress_level=_DISPLAY_PNG_COMPRESS_LEVEL,
                )
            return buffer.getvalue()

    def render(self, selection: OmeRender) -> bytes:
        """Composite bounded strips (or cached planes) and encode PNG/JPEG in memory."""
        size = selection.output_size or self._level_size(selection.info, selection.level)
        strip_height = self._render_strip_height(size, len(selection.settings.settings))
        cached_rgb = self._composite_cached_plane(selection, size)
        if cached_rgb is not None:
            return self._encode_rgb(cached_rgb, size, selection.output_format)
        if selection.output_format == "jpeg":
            width, height = size
            rgb = np.empty((height, width, 3), dtype=np.uint8)
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                for region, strip in self._render_regions(handle, selection, size, strip_height):
                    rgb[region.y : region.y + region.height, region.x : region.x + region.width] = strip
            return self._encode_rgb(rgb, size, "jpeg")
        with self._acquire_handle(selection.storage, selection.source_version) as handle, BytesIO() as buffer:
            write_png(
                buffer,
                size,
                3,
                self._render_regions(handle, selection, size, strip_height),
                compress_level=_DISPLAY_PNG_COMPRESS_LEVEL,
            )
            return buffer.getvalue()

    def resolve_thumbnail(self, project_id: UUID, media_id: UUID, *, z: int, t: int) -> OmeRender:
        """Resolve effective display settings and ETag for a plane thumbnail."""
        info = self.media_service.validate_ome_plane_selection(project_id, media_id, z=z, t=t)
        return self.resolve_render(
            project_id, media_id, z=z, t=t, level=max(0, len(info.pyramid_levels) - 1), max_size=256
        )

    def render_thumbnail_from_selection(self, selection: OmeRender) -> bytes:
        """Composite a resolved thumbnail selection directly to JPEG without a PNG round-trip."""
        size = selection.output_size or self._level_size(selection.info, selection.level)
        width, height = size
        strip_height = self._render_strip_height(size, len(selection.settings.settings))
        rgb = self._composite_cached_plane(selection, size)
        if rgb is None:
            rgb = np.empty((height, width, 3), dtype=np.uint8)
            with self._acquire_handle(selection.storage, selection.source_version) as handle:
                for region, strip in self._render_regions(handle, selection, size, strip_height):
                    rgb[region.y : region.y + region.height, region.x : region.x + region.width] = strip
        with Image.fromarray(rgb, mode="RGB") as image, BytesIO() as buffer:
            thumbnail = crop_to_thumbnail(image=image, target_width=256, target_height=256)
            thumbnail.save(buffer, format="JPEG")
            return buffer.getvalue()

    def render_thumbnail(self, project_id: UUID, media_id: UUID, *, z: int, t: int) -> bytes:
        """Render a bounded, display-view-aware JPEG without registering or materializing a plane."""
        selection = self.resolve_thumbnail(project_id, media_id, z=z, t=t)
        return self.render_thumbnail_from_selection(selection)
