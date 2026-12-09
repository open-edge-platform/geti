# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import numpy as np

from app.models import MediaStorage
from app.models.ome import OmeChannelSetting, OmeChannelView
from app.services.ome.cache import OmeRenderCache, OmeRenderCacheConfig, PlaneCacheKey


def _mock_handle() -> MagicMock:
    handle = MagicMock()
    handle.__enter__.return_value = handle
    return handle


def test_handle_cache_reuses_open_handle_and_closes_on_source_change(tmp_path: Path) -> None:
    file_path = tmp_path / "sample.ome.tiff"
    file_path.write_bytes(b"v1")
    storage = MediaStorage(root=file_path)

    handles = [_mock_handle(), _mock_handle()]
    opened = iter(handles)
    opener = MagicMock(side_effect=lambda _: next(opened))

    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    try:
        with cache.acquire_handle(storage, "v1", opener) as h1:
            assert h1 is handles[0]
        with cache.acquire_handle(storage, "v1", opener) as h2:
            assert h2 is handles[0]
        assert opener.call_count == 1
        handles[0].close.assert_not_called()

        with cache.acquire_handle(storage, "v2", opener) as h3:
            assert h3 is handles[1]
        assert opener.call_count == 2
        handles[0].close.assert_called_once()
        handles[1].close.assert_not_called()
    finally:
        cache.close()
    handles[1].close.assert_called_once()


def test_handle_cache_evicts_lru_beyond_max_handles(tmp_path: Path) -> None:
    storages = []
    for index in range(3):
        path = tmp_path / f"sample_{index}.ome.tiff"
        path.write_bytes(b"data")
        storages.append(MediaStorage(root=path))

    handles = [_mock_handle() for _ in range(3)]
    handle_iter = iter(handles)
    opener = MagicMock(side_effect=lambda _: next(handle_iter))

    cache = OmeRenderCache(OmeRenderCacheConfig(max_handles=2, enable_cleanup_thread=False))
    try:
        with cache.acquire_handle(storages[0], "v1", opener):
            pass
        with cache.acquire_handle(storages[1], "v1", opener):
            pass
        # Touch storage 0 so storage 1 becomes least recently used.
        with cache.acquire_handle(storages[0], "v1", opener):
            pass
        with cache.acquire_handle(storages[2], "v1", opener):
            pass
        handles[0].close.assert_not_called()
        handles[1].close.assert_called_once()
        handles[2].close.assert_not_called()
    finally:
        cache.close()


def test_handle_cache_ttl_eviction(tmp_path: Path) -> None:
    path = tmp_path / "sample.ome.tiff"
    path.write_bytes(b"data")
    storage = MediaStorage(root=path)
    handle = _mock_handle()

    cache = OmeRenderCache(OmeRenderCacheConfig(handle_ttl=10.0, enable_cleanup_thread=False))
    try:
        with cache.acquire_handle(storage, "v1", lambda _: handle):
            pass
        assert cache.evict_expired(now=time.monotonic() + 5.0) == 0
        handle.close.assert_not_called()
        assert cache.evict_expired(now=time.monotonic() + 15.0) == 1
        handle.close.assert_called_once()
    finally:
        cache.close()


def test_handle_cache_serializes_concurrent_access(tmp_path: Path) -> None:
    path = tmp_path / "sample.ome.tiff"
    path.write_bytes(b"data")
    storage = MediaStorage(root=path)
    opener = MagicMock(side_effect=lambda _: _mock_handle())

    overlap_detected = False
    active = 0
    guard = threading.Lock()
    barrier = threading.Barrier(4)

    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    try:
        # Warm handle cache so all threads contend on the same cached handle.
        with cache.acquire_handle(storage, "v1", opener):
            pass

        def reader() -> None:
            nonlocal active, overlap_detected
            barrier.wait(timeout=2.0)
            with cache.acquire_handle(storage, "v1", opener):
                with guard:
                    active += 1
                    if active > 1:
                        overlap_detected = True
                time.sleep(0.01)
                with guard:
                    active -= 1

        threads = [threading.Thread(target=reader) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=3.0)

        assert not overlap_detected
        assert opener.call_count == 1
    finally:
        cache.close()


def test_release_waits_for_active_reader_before_closing_handle(tmp_path: Path) -> None:
    path = tmp_path / "sample.ome.tiff"
    path.write_bytes(b"data")
    storage = MediaStorage(root=path)
    events: list[str] = []
    handle = _mock_handle()
    handle.close.side_effect = lambda: events.append("handle_closed")

    reader_entered = threading.Event()
    release_started = threading.Event()

    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    try:

        def reader() -> None:
            with cache.acquire_handle(storage, "v1", lambda _: handle):
                reader_entered.set()
                release_started.wait(timeout=2.0)
                time.sleep(0.05)
                events.append("reader_done")

        def releaser() -> None:
            assert reader_entered.wait(timeout=2.0)
            release_started.set()
            cache.release(storage=storage)

        t_reader = threading.Thread(target=reader)
        t_releaser = threading.Thread(target=releaser)
        t_reader.start()
        t_releaser.start()
        t_reader.join(timeout=3.0)
        t_releaser.join(timeout=3.0)

        assert events == ["reader_done", "handle_closed"]
        handle.close.assert_called_once()
    finally:
        cache.close()


def test_pixel_cache_lru_byte_eviction_and_oversized_bypass() -> None:
    cache = OmeRenderCache(
        OmeRenderCacheConfig(
            max_pixel_bytes=200,
            max_single_channel_bytes=120,
            enable_cleanup_thread=False,
        )
    )
    plane_key = PlaneCacheKey(media_id=str(uuid4()), source_version="v1", z=0, t=0, level=0)
    try:
        # 10x10 uint8 = 100 bytes each; budget fits at most 2 planes.
        p0 = np.full((10, 10), 1, dtype=np.uint8)
        p1 = np.full((10, 10), 2, dtype=np.uint8)
        p2 = np.full((10, 10), 3, dtype=np.uint8)
        cache.put_channel_plane(plane_key, 0, p0)
        cache.put_channel_plane(plane_key, 1, p1)
        assert cache.pixel_cache_bytes == 200

        # Mutating caller buffer must not affect cached read-only copy.
        p0.fill(99)
        hit = cache.get_channel_planes(plane_key, [0])
        assert 0 in hit
        assert not hit[0].flags.writeable
        assert int(hit[0][0, 0]) == 1

        # Inserting p2 should evict channel 1 (LRU), keeping channel 0 (recently read) and 2.
        cache.put_channel_plane(plane_key, 2, p2)
        assert cache.pixel_cache_bytes == 200
        remaining = cache.get_channel_planes(plane_key, [0, 1, 2])
        assert set(remaining) == {0, 2}

        # Oversized channel (> 120 bytes) is ignored without evicting existing entries.
        oversized = np.zeros((20, 20), dtype=np.uint8)
        cache.put_channel_plane(plane_key, 3, oversized)
        assert cache.pixel_cache_bytes == 200
        assert cache.get_channel_planes(plane_key, [3]) == {}
    finally:
        cache.close()


def test_pixel_cache_zero_copy_only_when_buffer_not_shared() -> None:
    cache = OmeRenderCache(
        OmeRenderCacheConfig(
            max_pixel_bytes=400,
            max_single_channel_bytes=200,
            enable_cleanup_thread=False,
        )
    )
    plane_key = PlaneCacheKey(media_id=str(uuid4()), source_version="v1", z=0, t=0, level=0)
    try:
        # Standalone (1, H, W)[0] view owns exact same byte count -> transferred without copy.
        single = np.arange(100, dtype=np.uint8).reshape(1, 10, 10)
        view = single[0]
        stored = cache.put_channel_plane(plane_key, 0, view, copy=False)
        assert stored is view
        assert not stored.flags.writeable

        # Slice of a larger multi-channel buffer -> still copied to avoid pinning the larger buffer.
        multi = np.arange(200, dtype=np.uint8).reshape(2, 10, 10)
        slice_view = multi[0]
        stored_copy = cache.put_channel_plane(plane_key, 1, slice_view, copy=False)
        assert stored_copy is not slice_view
        assert stored_copy.base is None
        assert not stored_copy.flags.writeable
    finally:
        cache.close()


def test_default_view_cache_and_release() -> None:
    cache = OmeRenderCache(OmeRenderCacheConfig(max_default_views=2, enable_cleanup_thread=False))
    m1, m2, m3 = uuid4(), uuid4(), uuid4()
    view = OmeChannelView(
        settings=[OmeChannelSetting(channel=0, color="#FFFFFF", enabled=True, window_min=0, window_max=255)],
        is_default=True,
    )
    try:
        cache.put_default_view(m1, "v1", view)
        cache.put_default_view(m2, "v1", view)
        assert cache.get_default_view(m1, "v1") == view
        cache.put_default_view(m3, "v1", view)
        assert cache.get_default_view(m2, "v1") is None
        assert cache.get_default_view(m1, "v1") == view

        cache.release(media_id=m1)
        assert cache.get_default_view(m1, "v1") is None
    finally:
        cache.close()


def test_release_under_closes_matching_project_handles_and_evicts_project_caches(tmp_path: Path) -> None:
    p1 = tmp_path / "project_a" / "dataset" / "a.ome.tiff"
    p2 = tmp_path / "project_b" / "dataset" / "b.ome.tiff"
    p1.parent.mkdir(parents=True)
    p2.parent.mkdir(parents=True)
    p1.write_bytes(b"a")
    p2.write_bytes(b"b")

    project_a, project_b = uuid4(), uuid4()
    media_a, media_b = uuid4(), uuid4()
    key_a = PlaneCacheKey(media_id=str(media_a), source_version="v1", z=0, t=0, level=0, project_id=str(project_a))
    key_b = PlaneCacheKey(media_id=str(media_b), source_version="v1", z=0, t=0, level=0, project_id=str(project_b))
    view = OmeChannelView(
        settings=[OmeChannelSetting(channel=0, color="#FFFFFF", enabled=True, window_min=0, window_max=255)],
        is_default=True,
    )

    h1, h2 = _mock_handle(), _mock_handle()
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    try:
        with cache.acquire_handle(MediaStorage(root=p1), "v1", lambda _: h1):
            pass
        with cache.acquire_handle(MediaStorage(root=p2), "v1", lambda _: h2):
            pass
        cache.put_channel_plane(key_a, 0, np.zeros((10, 10), dtype=np.uint8))
        cache.put_channel_plane(key_b, 0, np.ones((10, 10), dtype=np.uint8))
        cache.put_default_view(media_a, "v1", view, project_id=project_a)
        cache.put_default_view(media_b, "v1", view, project_id=project_b)
        assert cache.pixel_cache_bytes == 200

        cache.release_under(tmp_path / "project_a", project_id=project_a)

        h1.close.assert_called_once()
        h2.close.assert_not_called()
        assert cache.get_channel_planes(key_a, [0]) == {}
        assert 0 in cache.get_channel_planes(key_b, [0])
        assert cache.pixel_cache_bytes == 100
        assert cache.get_default_view(media_a, "v1") is None
        assert cache.get_default_view(media_b, "v1") == view
    finally:
        cache.close()
    h2.close.assert_called_once()


def test_cleanup_thread_starts_and_stops_cleanly() -> None:
    cache = OmeRenderCache(OmeRenderCacheConfig(handle_cleanup_interval=0.05, enable_cleanup_thread=True))
    assert cache._cleanup_thread is not None
    assert cache._cleanup_thread.is_alive()
    cache.close()
    assert not cache._cleanup_thread.is_alive()
