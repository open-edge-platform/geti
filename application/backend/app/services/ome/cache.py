# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""App-scoped server-side caches for interactive OME display rendering."""

from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
from uuid import UUID

import numpy as np
from loguru import logger

from app.models import MediaStorage
from app.models.ome import OmeChannelView
from app.services.ome.protocols import OmeImageHandle


@dataclass(frozen=True)
class PlaneCacheKey:
    """Identifies a rendered plane or region independent of channel display settings."""

    media_id: str
    source_version: str
    z: int
    t: int
    level: int
    output_size: tuple[int, int] | None = None
    region: tuple[int, int, int, int] | None = None
    project_id: str | None = None


PixelCacheKey = tuple[PlaneCacheKey, int]


@dataclass(frozen=True)
class OmeRenderCacheConfig:
    """Configuration for OME handle, decoded-plane, and default-view caches."""

    handle_ttl: float = 30.0
    handle_cleanup_interval: float = 5.0
    max_handles: int = 16
    max_pixel_bytes: int = 256 * 1024 * 1024
    max_single_channel_bytes: int = 64 * 1024 * 1024
    max_default_views: int = 256
    enable_cleanup_thread: bool = True


@dataclass
class _HandleEntry:
    handle: OmeImageHandle
    storage_root: Path
    effective_path: Path
    source_version: str
    lock: Lock = field(default_factory=Lock)
    last_access: float = field(default_factory=monotonic)
    closed: bool = False


class OmeRenderCache:
    """Thread-safe app-scoped cache for OME handles, raw decoded channels, and default views.

    - **Handle cache**: Keeps recently opened ``OmeImageHandle`` instances alive with a
      per-handle lock and TTL eviction so ``tifffile.TiffFile`` and OME-XML are not
      reparsed on every render request.
    - **Pixel cache**: Bounded byte-sized LRU cache of raw decoded 2D channel arrays keyed by
      ``(media_id, source_version, z, t, level, output_size, channel)`` so contrast, color,
      and channel-toggle edits re-composite in memory with zero TIFF I/O.
    - **Default view cache**: Bounded LRU cache of server-computed default channel views
      keyed by ``(media_id, source_version)`` so ``GET /channel-view`` and ``304``
      revalidation do not decode pixels after the first computation.
    """

    def __init__(self, config: OmeRenderCacheConfig | None = None) -> None:
        self._config = config or OmeRenderCacheConfig()
        self._handles: OrderedDict[str, _HandleEntry] = OrderedDict()
        self._handles_lock = Lock()

        self._pixels: OrderedDict[PixelCacheKey, np.ndarray] = OrderedDict()
        self._pixel_bytes: int = 0
        self._pixel_lock = Lock()

        self._default_views: OrderedDict[tuple[str, str], tuple[str | None, OmeChannelView]] = OrderedDict()
        self._view_lock = Lock()

        self._stop_event = Event()
        self._cleanup_thread: Thread | None = None
        if self._config.enable_cleanup_thread and self._config.handle_cleanup_interval > 0:
            self._cleanup_thread = Thread(
                target=self._cleanup_loop,
                daemon=True,
                name="OmeRenderCacheCleanup",
            )
            self._cleanup_thread.start()

    @property
    def config(self) -> OmeRenderCacheConfig:
        """Return the active cache configuration."""
        return self._config

    @property
    def max_single_channel_bytes(self) -> int:
        """Maximum byte size of a single 2D channel plane eligible for pixel caching."""
        return min(self._config.max_single_channel_bytes, self._config.max_pixel_bytes)

    @property
    def pixel_cache_bytes(self) -> int:
        """Current resident bytes in the decoded-plane LRU cache."""
        with self._pixel_lock:
            return self._pixel_bytes

    @staticmethod
    def _close_entry(entry: _HandleEntry) -> None:
        with entry.lock:
            if not entry.closed:
                entry.closed = True
                try:
                    entry.handle.close()
                except Exception:
                    logger.warning("Failed closing cached OME handle for {}", entry.effective_path)

    def _lookup_handle(self, path_key: str, source_version: str) -> tuple[_HandleEntry | None, _HandleEntry | None]:
        with self._handles_lock:
            existing = self._handles.get(path_key)
            if existing is None:
                return None, None
            if existing.source_version == source_version:
                self._handles.move_to_end(path_key)
                existing.last_access = monotonic()
                return existing, None
            return None, self._handles.pop(path_key)

    def _insert_handle(self, path_key: str, candidate: _HandleEntry) -> tuple[_HandleEntry, list[_HandleEntry]]:
        to_close: list[_HandleEntry] = []
        with self._handles_lock:
            existing = self._handles.get(path_key)
            if existing is not None and existing.source_version == candidate.source_version:
                self._handles.move_to_end(path_key)
                existing.last_access = monotonic()
                return existing, [candidate]
            if existing is not None:
                to_close.append(self._handles.pop(path_key))
            self._handles[path_key] = candidate
            while len(self._handles) > self._config.max_handles:
                _, oldest = self._handles.popitem(last=False)
                to_close.append(oldest)
            return candidate, to_close

    @contextmanager
    def acquire_handle(
        self,
        storage: MediaStorage,
        source_version: str,
        opener: Callable[[MediaStorage], OmeImageHandle],
    ) -> Iterator[OmeImageHandle]:
        """Borrow a cached handle under its per-handle lock, opening or refreshing if needed."""
        if self._config.max_handles <= 0 or self._config.handle_ttl <= 0:
            with opener(storage) as handle:
                yield handle
            return

        effective_path = storage.effective_path.resolve()
        storage_root = storage.root.resolve()
        path_key = str(effective_path)

        while True:
            entry, stale = self._lookup_handle(path_key, source_version)
            if stale is not None:
                self._close_entry(stale)

            if entry is None:
                candidate = _HandleEntry(
                    handle=opener(storage),
                    storage_root=storage_root,
                    effective_path=effective_path,
                    source_version=source_version,
                )
                entry, evicted = self._insert_handle(path_key, candidate)
                for old in evicted:
                    self._close_entry(old)

            with entry.lock:
                if entry.closed:
                    continue
                entry.last_access = monotonic()
                yield entry.handle
                entry.last_access = monotonic()
                return

    def get_channel_planes(self, plane_key: PlaneCacheKey, channels: list[int]) -> dict[int, np.ndarray]:
        """Look up cached raw 2D channel arrays, updating LRU recency on hits."""
        if self._config.max_pixel_bytes <= 0 or not channels:
            return {}
        found: dict[int, np.ndarray] = {}
        with self._pixel_lock:
            for channel in channels:
                key: PixelCacheKey = (plane_key, channel)
                plane = self._pixels.get(key)
                if plane is not None:
                    self._pixels.move_to_end(key)
                    found[channel] = plane
        return found

    def put_channel_plane(
        self,
        plane_key: PlaneCacheKey,
        channel: int,
        plane: np.ndarray,
        *,
        copy: bool = True,
    ) -> np.ndarray:
        """Store a read-only 2D channel plane within the byte budget and return the stored array.

        When ``copy=False`` and ``plane`` is C-contiguous without sharing a larger backing buffer,
        the cache takes ownership in place to avoid duplicating large planes in memory.
        """
        limit = self.max_single_channel_bytes
        if limit <= 0 or plane.nbytes > limit:
            return plane
        owns_exact_buffer = plane.flags.c_contiguous and (
            plane.base is None
            or (isinstance(plane.base, np.ndarray) and plane.base.nbytes == plane.nbytes and plane.base.base is None)
        )
        if copy or not owns_exact_buffer:
            # Copy to detach from caller mutations or any larger multi-channel read buffer.
            cached = np.array(plane, copy=True, order="C")
        else:
            cached = plane
        cached.setflags(write=False)
        key: PixelCacheKey = (plane_key, channel)
        with self._pixel_lock:
            previous = self._pixels.pop(key, None)
            if previous is not None:
                self._pixel_bytes -= previous.nbytes
            self._pixels[key] = cached
            self._pixel_bytes += cached.nbytes
            while self._pixel_bytes > self._config.max_pixel_bytes and self._pixels:
                _, evicted = self._pixels.popitem(last=False)
                self._pixel_bytes -= evicted.nbytes
        return cached

    def get_default_view(self, media_id: UUID | str, source_version: str) -> OmeChannelView | None:
        """Return the cached default channel view for ``(media_id, source_version)``, if present."""
        if self._config.max_default_views <= 0:
            return None
        key = (str(media_id), source_version)
        with self._view_lock:
            entry = self._default_views.get(key)
            if entry is not None:
                self._default_views.move_to_end(key)
                return entry[1]
            return None

    def put_default_view(
        self,
        media_id: UUID | str,
        source_version: str,
        view: OmeChannelView,
        *,
        project_id: UUID | str | None = None,
    ) -> None:
        """Cache a server-computed default channel view bounded by ``max_default_views``."""
        if self._config.max_default_views <= 0:
            return
        key = (str(media_id), source_version)
        project_key = str(project_id) if project_id is not None else None
        with self._view_lock:
            self._default_views[key] = (project_key, view)
            self._default_views.move_to_end(key)
            while len(self._default_views) > self._config.max_default_views:
                self._default_views.popitem(last=False)

    def release(self, *, media_id: UUID | str | None = None, storage: MediaStorage | Path | None = None) -> None:
        """Close cached handles and evict pixel/default-view entries for deleted or replaced media."""
        if media_id is not None:
            media_key = str(media_id)
            with self._pixel_lock:
                for key in [k for k in self._pixels if k[0].media_id == media_key]:
                    removed = self._pixels.pop(key)
                    self._pixel_bytes -= removed.nbytes
            with self._view_lock:
                for key in [k for k in self._default_views if k[0] == media_key]:
                    self._default_views.pop(key)

        if storage is not None:
            target_root = storage.root.resolve() if isinstance(storage, MediaStorage) else storage.resolve()
            target_effective = storage.effective_path.resolve() if isinstance(storage, MediaStorage) else target_root
            to_close: list[_HandleEntry] = []
            with self._handles_lock:
                for key in list(self._handles):
                    entry = self._handles[key]
                    if (
                        entry.storage_root == target_root
                        or entry.effective_path == target_effective
                        or entry.effective_path.is_relative_to(target_root)
                    ):
                        to_close.append(self._handles.pop(key))
            for entry in to_close:
                self._close_entry(entry)

    def release_under(self, path_prefix: Path, *, project_id: UUID | str | None = None) -> None:
        """Close cached handles under ``path_prefix`` and evict project pixel/default-view entries."""
        resolved_prefix = path_prefix.resolve()
        to_close: list[_HandleEntry] = []
        with self._handles_lock:
            for key in list(self._handles):
                entry = self._handles[key]
                if entry.storage_root.is_relative_to(resolved_prefix) or entry.effective_path.is_relative_to(
                    resolved_prefix
                ):
                    to_close.append(self._handles.pop(key))
        for entry in to_close:
            self._close_entry(entry)

        if project_id is not None:
            project_key = str(project_id)
            with self._pixel_lock:
                for key in [k for k in self._pixels if k[0].project_id == project_key]:
                    removed = self._pixels.pop(key)
                    self._pixel_bytes -= removed.nbytes
            with self._view_lock:
                view_keys = [
                    k for k, (entry_project_id, _) in self._default_views.items() if entry_project_id == project_key
                ]
                for key in view_keys:
                    self._default_views.pop(key)

    def evict_expired(self, *, now: float | None = None) -> int:
        """Close and evict handles idle longer than ``handle_ttl``."""
        current = monotonic() if now is None else now
        expired: list[_HandleEntry] = []
        with self._handles_lock:
            for key in list(self._handles):
                entry = self._handles[key]
                if current - entry.last_access >= self._config.handle_ttl:
                    expired.append(self._handles.pop(key))
        for entry in expired:
            self._close_entry(entry)
        return len(expired)

    def _cleanup_loop(self) -> None:
        while not self._stop_event.wait(timeout=self._config.handle_cleanup_interval):
            try:
                evicted = self.evict_expired()
                if evicted:
                    logger.debug("Evicted {} idle OME handle(s) from render cache", evicted)
            except Exception:
                logger.exception("Error during OME render cache cleanup")

    def close(self) -> None:
        """Stop the cleanup thread, close all cached handles, and clear in-memory caches."""
        self._stop_event.set()
        if self._cleanup_thread is not None:
            self._cleanup_thread.join(timeout=5)
        with self._handles_lock:
            entries = list(self._handles.values())
            self._handles.clear()
        for entry in entries:
            self._close_entry(entry)
        with self._pixel_lock:
            self._pixels.clear()
            self._pixel_bytes = 0
        with self._view_lock:
            self._default_views.clear()
        logger.debug("OmeRenderCache closed, all handles and cached planes released")
