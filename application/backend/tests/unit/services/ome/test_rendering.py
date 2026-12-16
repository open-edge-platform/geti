# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import builtins
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from app.models import MediaStorage, Region
from app.models.ome import (
    OmeChannelInfo,
    OmeChannelSetting,
    OmeChannelSettings,
    OmeImageMetadata,
    OmePyramidLevel,
    RgbProjection,
)
from app.services.base import InvalidImageError, ResourceNotFoundError
from app.services.ome.cache import OmeRenderCache, OmeRenderCacheConfig
from app.services.ome.projection import window_channel
from app.services.ome.rendering import (
    InvalidChannelViewError,
    InvalidRenderSelectionError,
    OmeRender,
    OmeRenderingService,
    composite_channels,
    parse_channel_override,
)

ASSETS = Path(__file__).parents[3] / "assets" / "ome"


@pytest.mark.parametrize(
    ("minimum", "maximum", "values"),
    [(10, 110, [-10, 10, 60, 110, 150]), (-100, 100, [-200, -100, 0, 100, 200])],
)
def test_window_boundaries(minimum, maximum, values):
    np.testing.assert_array_equal(window_channel(np.array(values), minimum, maximum), [0, 0, 127, 255, 255])


@pytest.mark.parametrize(("minimum", "maximum"), [(10.0, 50000.0), (0.1, 4095.9)])
def test_uint16_window_matches_direct_scaling_across_strip_sizes(minimum, maximum):
    values = np.arange(65536, dtype=np.uint16).reshape(256, 256)
    expected = window_channel(values, minimum, maximum)
    strip = np.tile(values, (1, 4))

    np.testing.assert_array_equal(window_channel(strip, minimum, maximum), np.tile(expected, (1, 4)), strict=True)


def test_window_with_large_finite_range():
    pixels = np.array([-1e308, -5e307, 0, 5e307, 1e308])
    np.testing.assert_array_equal(window_channel(pixels, -1e308, 1e308), [0, 63, 127, 191, 255])


def test_compositing_colors_clipping_and_disabled_channel():
    settings = parse_channel_override("0|0:100$FF0080,1|0:100$FF8000,2|0:100$FFFFFF").settings
    settings[2] = settings[2].model_copy(update={"enabled": False})
    pixels = np.array([[[0, 50, 100]], [[100, 50, 100]], [[100, 100, 100]]])

    np.testing.assert_array_equal(
        composite_channels(pixels, settings),
        [[[255, 128, 0], [254, 63, 63], [255, 128, 128]]],
    )


@pytest.mark.parametrize(
    ("override", "values", "expected"),
    [
        ("0|0:100$FFFFFF", [50], [127, 127, 127]),
        ("0|0:100$FF0000,1|25:75$00FF00,2|0:200$0000FF", [25, 80, 100], [63, 255, 127]),
    ],
)
def test_compositing_grayscale_and_rgb(override, values, expected):
    pixels = np.array(values, dtype=np.uint16).reshape(-1, 1, 1)
    rgb = composite_channels(pixels, parse_channel_override(override).settings)

    assert rgb.dtype == np.uint8
    np.testing.assert_array_equal(rgb, [[expected]])


def test_empty_view_is_rgb_black():
    np.testing.assert_array_equal(composite_channels(np.empty((0, 2, 3)), []), np.zeros((2, 3, 3)))


@pytest.mark.parametrize("pixels", [np.zeros((2, 2)), np.zeros((1, 2, 2)), np.zeros((0, 2, 2), dtype=complex)])
def test_invalid_pixels(pixels):
    with pytest.raises(InvalidImageError):
        composite_channels(pixels, [])


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "0|0:1",
        "0|0:1$FFFFFF,",
        "0|0:1$#FFFFFF",
        "0|0:1$FFFFFG",
        "-1|0:1$FFFFFF",
        "0|1:1$FFFFFF",
        "0|2:1$FFFFFF",
        "0|nan:1$FFFFFF",
        "0|0:inf$FFFFFF",
        "0|0:1$FFFFFF,0|0:1$FF0000",
        "0.5|0:1$FFFFFF",
    ],
)
def test_invalid_channel_override(value):
    with pytest.raises(InvalidChannelViewError):
        parse_channel_override(value)


def test_override_normalizes_colors_and_allows_shared_colors():
    view = parse_channel_override("0|-1.5:2.5$ffffff,1|0:1$ffffff")
    assert [setting.color for setting in view.settings] == ["#FFFFFF", "#FFFFFF"]
    assert view.settings[0].window_min == -1.5
    assert parse_channel_override("").settings == []


@pytest.mark.parametrize(
    "update",
    [
        {"channel": -1},
        {"color": "white"},
        {"window_min": 1},
        {"window_max": -1},
        {"window_min": float("nan")},
        {"window_max": float("inf")},
    ],
)
def test_invalid_setting(update):
    with pytest.raises(ValidationError):
        OmeChannelSetting.model_validate({"channel": 0, "color": "#FFFFFF", "window_min": 0, "window_max": 1, **update})


@pytest.fixture
def rendering(tmp_path, request):
    source = tmp_path / "source.ome.tiff"
    source.write_bytes((ASSETS / getattr(request, "param", "xyczt.ome.tiff")).read_bytes())
    from app.services.ome import OmeReaderRegistry

    storage = MediaStorage(root=source)
    with OmeReaderRegistry().get_reader(storage).open(storage) as handle:
        info = OmeImageMetadata(**handle.info.model_dump(), channel_projection=RgbProjection(channels=()))
    media_service = Mock()
    media_service.get_ome_image_info.return_value = info
    media_service.get_media_storage.return_value = storage
    service = OmeRenderingService(media_service)
    with patch.object(service, "_repository") as repository:
        repository.return_value.get_by_id.return_value = None
        yield service, uuid4(), uuid4(), info


def test_thumbnail_bounds_sampling_at_lowest_level(rendering):
    service, project_id, media_id, info = rendering
    large = info.model_copy(
        update={
            "size_x": 40000,
            "size_y": 30000,
            "pyramid_levels": [
                OmePyramidLevel(level=0, width=40000, height=30000),
                OmePyramidLevel(level=1, width=20000, height=15000),
            ],
        }
    )
    service.media_service.validate_ome_plane_selection.return_value = large
    service.media_service.get_ome_image_info.return_value = large
    handle = MagicMock()
    handle.__enter__.return_value = handle
    handle.read_region.return_value = np.zeros((1, 192, 256), dtype=np.uint16)
    with (
        patch.object(service, "_open_image", return_value=handle),
        patch.object(service, "_get_channel_view", return_value=parse_channel_override("0|0:65535$FFFFFF")),
        patch.object(service, "render", side_effect=AssertionError("thumbnails should not PNG-encode")),
    ):
        content = service.render_thumbnail(project_id, media_id, z=0, t=0)
    handle.read_region.assert_called_once_with(
        z=0,
        t=0,
        level=1,
        channels=[0],
        output_size=(256, 192),
        output_region=Region(x=0, y=0, width=256, height=192),
    )
    with Image.open(BytesIO(content)) as thumbnail:
        assert thumbnail.format == "JPEG"
        assert thumbnail.size == (256, 256)


def test_reset_channel_view_deletes_saved_row_and_returns_defaults(rendering):
    service, project_id, media_id, info = rendering
    view = service.reset_channel_view(project_id, media_id)
    assert view.is_default
    assert len(view.settings) == info.size_c
    service._repository.return_value.delete.assert_called_once_with(str(media_id))


def test_defaults_are_sampled_deterministically_without_creating_db_row(rendering):
    service, project_id, media_id, info = rendering
    with patch.object(service.registry, "get_reader", wraps=service.registry.get_reader) as reader:
        first = service.get_channel_view(project_id, media_id)
        second = service.get_channel_view(project_id, media_id)
    assert first == second
    assert first.is_default
    assert len(first.settings) == info.size_c
    assert all(setting.enabled == (setting.channel < 3) for setting in first.settings)
    assert all(setting.window_min < setting.window_max for setting in first.settings)
    assert reader.call_count == 2
    service._repository.return_value.save.assert_not_called()


def test_render_returns_png_bytes_and_canonical_etag(rendering):
    service, project_id, media_id, _ = rendering
    override = parse_channel_override("0|0:100$ff0000,1|0:100$00ff00")
    selection = service.resolve_render(project_id, media_id, override=override)
    with patch.object(service.registry, "get_reader", wraps=service.registry.get_reader) as reader:
        content = service.render(selection)
        assert service.render(selection) == content
    assert reader.call_count == 2
    reordered = OmeChannelSettings(settings=list(reversed(override.settings)))
    assert service.resolve_render(project_id, media_id, override=reordered).etag == selection.etag
    assert isinstance(content, bytes)
    with Image.open(BytesIO(content)) as image:
        assert image.mode == "RGB"
        assert image.size == (selection.info.size_x, selection.info.size_y)


def test_source_version_changes_etag(rendering):
    service, project_id, media_id, _ = rendering
    override = parse_channel_override("")
    first = service.resolve_render(project_id, media_id, override=override)
    first.storage.root.write_bytes(first.storage.root.read_bytes() + b"\0")
    second = service.resolve_render(project_id, media_id, override=override)
    assert first.etag != second.etag


def test_missing_source_returns_resource_not_found(rendering):
    service, project_id, media_id, _ = rendering
    service.media_service.get_media_storage.return_value.root.unlink()
    with pytest.raises(ResourceNotFoundError, match="payload was not found"):
        service.resolve_render(project_id, media_id, override=parse_channel_override(""))


def test_corrupt_source_reports_invalid_image(rendering):
    service, project_id, media_id, _ = rendering
    service.media_service.get_media_storage.return_value.root.write_bytes(b"not a TIFF")
    with pytest.raises(InvalidImageError, match="no longer readable"):
        service.get_channel_view(project_id, media_id)
    selection = service.resolve_render(project_id, media_id, override=parse_channel_override(""))
    with pytest.raises(InvalidImageError, match="no longer readable"):
        service.render(selection)


@pytest.mark.parametrize("value", [0.0, float("nan"), float("inf")])
def test_constant_or_nonfinite_samples_use_declared_range(rendering, value):
    service, _, _, info = rendering
    reader = Mock()
    handle = MagicMock()
    handle.read_region.return_value = np.full((3, 4, 5), value)
    reader.open.return_value = handle
    handle.__enter__.return_value = handle
    with patch.object(service.registry, "get_reader", return_value=reader):
        view = service._default_view(info, MediaStorage(root=Path("image")))
    assert all((setting.window_min, setting.window_max) == (0, 65535) for setting in view.settings)


def test_default_sampling_is_bounded_and_uses_midplane_lowest_level(rendering):
    service, _, _, info = rendering
    info = info.model_copy(
        update={
            "size_x": 100000,
            "size_y": 80000,
            "size_z": 10,
            "size_t": 8,
            "size_c": 4,
            "pyramid_levels": [
                OmePyramidLevel(level=0, width=100000, height=80000),
                OmePyramidLevel(level=1, width=10000, height=8000),
            ],
            "channels": [],
        }
    )
    reader = Mock()
    handle = MagicMock()
    handle.read_region.return_value = np.tile(np.arange(20, dtype=np.uint16).reshape(1, 4, 5), (3, 1, 1))
    reader.open.return_value = handle
    handle.__enter__.return_value = handle
    storage = MediaStorage(root=Path("image"))
    with patch.object(service.registry, "get_reader", return_value=reader):
        view = service._default_view(info, storage)
    handle.read_region.assert_called_once_with(level=1, z=5, t=4, channels=[0, 1, 2], output_size=(256, 205))
    assert len(view.settings) == 4
    assert not view.settings[3].enabled
    assert [setting.color for setting in view.settings] == ["#FF0000", "#00FF00", "#0000FF", "#00FFFF"]
    assert (view.settings[0].window_min, view.settings[0].window_max) == tuple(np.percentile(np.arange(20), (1, 99)))
    assert view.settings[3].window_min == 0
    assert view.settings[3].window_max == 65535


def test_default_channel_colors_are_deterministic_and_distinct_before_cycling(rendering):
    service, _, _, info = rendering
    multi_channel = info.model_copy(
        update={
            "size_c": 15,
            "channels": [OmeChannelInfo(index=4, color="#123456")],
        }
    )
    single_channel = info.model_copy(update={"size_c": 1, "channels": []})
    reader = Mock()
    handle = MagicMock()
    handle.__enter__.return_value = handle
    reader.open.return_value = handle
    storage = MediaStorage(root=Path("image"))

    handle.read_region.return_value = np.zeros((3, 4, 5), dtype=np.uint16)
    with patch.object(service.registry, "get_reader", return_value=reader):
        first = service._default_view(multi_channel, storage)
        second = service._default_view(multi_channel, storage)

    colors = [setting.color for setting in first.settings]
    assert colors == [setting.color for setting in second.settings]
    assert colors[:3] == ["#FF0000", "#00FF00", "#0000FF"]
    assert colors[4] == "#123456"
    # Excluding channel 4 (metadata override), the remaining 11 indices in 0..11 are distinct and cycle at 12.
    assert len(set(colors[:12])) == 12
    assert "#FFFFFF" not in colors
    assert colors[12:15] == colors[:3]

    handle.read_region.return_value = np.zeros((1, 4, 5), dtype=np.uint16)
    with patch.object(service.registry, "get_reader", return_value=reader):
        single_view = service._default_view(single_channel, storage)
    assert [setting.color for setting in single_view.settings] == ["#FFFFFF"]


@pytest.mark.parametrize(
    "selection", [{"z": -1}, {"z": 1000}, {"t": 1000}, {"level": -1}, {"level": 1000}, {"max_size": 0}]
)
def test_invalid_render_selection(rendering, selection):
    service, project_id, media_id, _ = rendering
    with pytest.raises(InvalidRenderSelectionError):
        service.resolve_render(project_id, media_id, **selection)


def test_out_of_range_channel(rendering):
    service, project_id, media_id, info = rendering
    view = parse_channel_override(f"{info.size_c}|0:100$FFFFFF")
    with pytest.raises(InvalidChannelViewError):
        service.resolve_render(project_id, media_id, override=view)
    with pytest.raises(InvalidChannelViewError):
        service.set_channel_view(project_id, media_id, view)


def test_downsample_uses_reader_output_size_and_distinct_key(rendering):
    service, project_id, media_id, _ = rendering
    view = parse_channel_override("0|0:100$FFFFFF")
    full = service.resolve_render(project_id, media_id, override=view)
    sampled = service.resolve_render(project_id, media_id, override=view, max_size=2)
    assert full.etag != sampled.etag
    with Image.open(BytesIO(service.render(sampled))) as image:
        assert max(image.size) == 2
    assert service.resolve_render(project_id, media_id, override=view, max_size=100).etag == full.etag


@pytest.mark.parametrize("max_size", [None, 16384, 40000])
@pytest.mark.parametrize("override", [None, "", "0|0:100$FFFFFF"])
@pytest.mark.parametrize("dimensions", [(40000, 30000), (16384, 16384)])
def test_oversized_output_is_rejected_before_reading_pixels(rendering, max_size, override, dimensions):
    service, project_id, media_id, info = rendering
    service.media_service.get_ome_image_info.return_value = info.model_copy(
        update={"size_x": dimensions[0], "size_y": dimensions[1], "pyramid_levels": []}
    )
    view = None if override is None else parse_channel_override(override)
    with (
        patch.object(service, "_open_image") as open_image,
        patch.object(service, "_get_channel_view") as get_view,
        pytest.raises(InvalidRenderSelectionError, match="384 MiB.*Use a smaller max_size"),
    ):
        service.resolve_render(project_id, media_id, override=view, max_size=max_size)
    open_image.assert_not_called()
    get_view.assert_not_called()


@pytest.mark.parametrize("output_format", ["png", "jpeg"])
@pytest.mark.parametrize("channel_count", [0, 1, 3, 64])
def test_render_budget_accepts_boundary_and_rejects_next_pixel(rendering, output_format, channel_count):
    service, project_id, media_id, info = rendering
    # Keep JPEG side lengths within libjpeg's 65500-pixel per-side limit while testing the exact byte budget.
    height = 1024 if output_format == "jpeg" else 1
    minimum, maximum = 1, 4 * 1024 * 1024
    while minimum < maximum:
        width = (minimum + maximum + 1) // 2
        estimated_bytes = 256 * 1024 * 1024 + width * (64 + 16 * channel_count)
        if output_format == "jpeg":
            estimated_bytes += 4 * width * height
        if estimated_bytes <= 384 * 1024 * 1024:
            minimum = width
        else:
            maximum = width - 1
    max_width = minimum
    view = parse_channel_override(",".join(f"{index}|0:100$FFFFFF" for index in range(channel_count)))
    info = info.model_copy(
        update={"size_x": max_width, "size_y": height, "size_c": max(1, channel_count), "pyramid_levels": []}
    )
    service.media_service.get_ome_image_info.return_value = info
    with patch.object(service, "_open_image") as open_image:
        selection = service.resolve_render(project_id, media_id, override=view, output_format=output_format)
        assert selection.output_size is None
        service.media_service.get_ome_image_info.return_value = info.model_copy(update={"size_x": max_width + 1})
        with pytest.raises(InvalidRenderSelectionError, match="working-memory budget"):
            service.resolve_render(project_id, media_id, override=view, output_format=output_format)
    open_image.assert_not_called()


def test_jpeg_rejects_dimensions_above_encoder_limit_while_png_allows_them(rendering):
    service, project_id, media_id, info = rendering
    view = parse_channel_override("0|0:100$FFFFFF")
    with patch.object(service, "_open_image") as open_image:
        for size_x, size_y in ((65500, 1), (1, 65500)):
            service.media_service.get_ome_image_info.return_value = info.model_copy(
                update={"size_x": size_x, "size_y": size_y, "pyramid_levels": []}
            )
            assert service.resolve_render(project_id, media_id, override=view, output_format="jpeg").output_size is None
        for size_x, size_y in ((65501, 1), (1, 65501)):
            service.media_service.get_ome_image_info.return_value = info.model_copy(
                update={"size_x": size_x, "size_y": size_y, "pyramid_levels": []}
            )
            with pytest.raises(InvalidRenderSelectionError, match="cannot exceed 65500 pixels per side"):
                service.resolve_render(project_id, media_id, override=view, output_format="jpeg")
            assert service.resolve_render(project_id, media_id, override=view, output_format="png").output_size is None
    open_image.assert_not_called()


def test_disabled_channels_do_not_consume_source_buffer_budget(rendering):
    service, project_id, media_id, info = rendering
    service.media_service.get_ome_image_info.return_value = info.model_copy(
        update={"size_x": 131072, "size_y": 1, "size_c": 64, "pyramid_levels": []}
    )
    view = parse_channel_override(",".join(f"{index}|0:100$FFFFFF" for index in range(64)))
    with pytest.raises(InvalidRenderSelectionError, match="64 enabled channels"):
        service.resolve_render(project_id, media_id, override=view)
    view = OmeChannelSettings(
        settings=[setting.model_copy(update={"enabled": setting.channel == 0}) for setting in view.settings]
    )
    selection = service.resolve_render(project_id, media_id, override=view)
    assert len(selection.settings.settings) == 1


def test_streaming_png_lifts_ceiling_and_aligns_strip_height_to_tiles(rendering):
    service, project_id, media_id, info = rendering
    # 6000x6000 and 8192x8192 (previously rejected at ~22 Mpx) now fit streaming PNG budget.
    for size in ((4096, 4096), (6000, 6000), (8192, 8192)):
        strip = service._render_strip_height(size, 3, output_format="png")
        assert strip >= 128
    # 4096x4096 with 3 or 4 channels gets the full 256-row tile-aligned strip.
    assert service._render_strip_height((4096, 4096), 3, output_format="png") == 256
    assert service._render_strip_height((4096, 4096), 4, output_format="png") == 256
    # Tile alignment snaps down cleanly to multiples or divisors of tile height.
    assert service._align_strip_height(174, 6000, 256, downsampled=False) == 128
    assert service._align_strip_height(256, 4096, 128, downsampled=False) == 256
    assert service._align_strip_height(174, 6000, 256, downsampled=True) == 174
    # JPEG still rejects 8192x8192 because full RGB buffer exceeds 128 MiB working allowance.
    with pytest.raises(InvalidRenderSelectionError, match="working-memory budget"):
        service._render_strip_height((8192, 8192), 3, output_format="jpeg")


def test_region_render_allows_gigapixel_viewport_and_caches_per_region(rendering):
    base_service, project_id, media_id, info = rendering
    # Full 40000x30000 level-0 plane is rejected, while a 2048x2048 viewport succeeds.
    large_info = info.model_copy(
        update={
            "size_x": 40000,
            "size_y": 30000,
            "pyramid_levels": [OmePyramidLevel(level=0, width=40000, height=30000)],
        }
    )
    base_service.media_service.get_ome_image_info.return_value = large_info
    view = parse_channel_override("0|0:100$FF0000")
    with pytest.raises(InvalidRenderSelectionError, match="working-memory budget"):
        base_service.resolve_render(project_id, media_id, override=view)
    with pytest.raises(InvalidRenderSelectionError, match="extends beyond"):
        base_service.resolve_render(
            project_id, media_id, override=view, region=Region(x=39000, y=0, width=2000, height=100)
        )
    viewport = Region(x=10000, y=8000, width=512, height=384)
    sel = base_service.resolve_render(project_id, media_id, override=view, region=viewport)
    assert sel.region == viewport
    sel_down = base_service.resolve_render(project_id, media_id, override=view, region=viewport, max_size=256)
    assert sel_down.output_size == (256, 192)
    assert sel_down.etag != sel.etag

    # Real file: verify cropped pixels match full-plane slice and full-level region canonicalizes to None.
    base_service.media_service.get_ome_image_info.return_value = info
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    cached_service = OmeRenderingService(base_service.media_service, cache=cache)
    try:
        with patch.object(cached_service, "_repository", base_service._repository):
            full_sel = cached_service.resolve_render(project_id, media_id, override=view)
            full_explicit = cached_service.resolve_render(
                project_id, media_id, override=view, region=Region(x=0, y=0, width=info.size_x, height=info.size_y)
            )
            assert full_explicit.region is None
            assert full_explicit.etag == full_sel.etag

            crop = Region(x=1, y=1, width=3, height=2)
            crop_sel = cached_service.resolve_render(project_id, media_id, override=view, region=crop)
            assert crop_sel.etag != full_sel.etag
            with Image.open(BytesIO(cached_service.render(full_sel))) as full_img:
                full_arr = np.asarray(full_img)
            with Image.open(BytesIO(cached_service.render(crop_sel))) as crop_img:
                crop_arr = np.asarray(crop_img)
            np.testing.assert_array_equal(crop_arr, full_arr[1:3, 1:4])

            # Scrubbing contrast on the same cached crop requires zero additional TIFF reads.
            with patch.object(cached_service, "_open_image", side_effect=AssertionError("should hit pixel cache")):
                scrub_sel = cached_service.resolve_render(
                    project_id, media_id, override=parse_channel_override("0|10:200$00FF00"), region=crop
                )
                with Image.open(BytesIO(cached_service.render(scrub_sel))) as scrubbed:
                    assert scrubbed.size == (3, 2)
    finally:
        cache.close()


@pytest.mark.parametrize("use_level", [False, True])
def test_large_image_can_render_with_safe_downsampling_or_pyramid_level(rendering, use_level):
    service, project_id, media_id, info = rendering
    service.media_service.get_ome_image_info.return_value = info.model_copy(
        update={
            "size_x": 40000,
            "size_y": 30000,
            "pyramid_levels": [
                OmePyramidLevel(level=0, width=40000, height=30000),
                OmePyramidLevel(level=1, width=512, height=384),
            ],
        }
    )
    selection = service.resolve_render(
        project_id,
        media_id,
        override=parse_channel_override("0|0:100$FFFFFF"),
        level=1 if use_level else 0,
        max_size=None if use_level else 512,
    )
    handle = MagicMock()
    handle.__enter__.return_value = handle
    handle.read_region.side_effect = lambda **kwargs: np.zeros(
        (1, (kwargs.get("output_region") or kwargs["region"]).height, 512), dtype=np.uint16
    )
    with patch.object(service, "_open_image", return_value=handle):
        content = service.render(selection)
    assert handle.read_region.call_count == 2
    for call in handle.read_region.call_args_list:
        assert call.kwargs["level"] == (1 if use_level else 0)
        assert call.kwargs["channels"] == [0]
        if use_level:
            assert call.kwargs["region"].width == 512
        else:
            assert call.kwargs["output_size"] == (512, 384)
            assert call.kwargs["output_region"].width == 512
    with Image.open(BytesIO(content)) as image:
        assert image.size == (512, 384)


def test_large_ome_zarr_context_avoids_full_tree_walk(tmp_path: Path):
    zarr_dir = tmp_path / "large.zarr"
    zarr_dir.mkdir()
    entrypoint = zarr_dir / "zarr.json"
    entrypoint.write_text('{"zarr_format": 3}', encoding="utf-8")
    (zarr_dir / "0").mkdir()
    (zarr_dir / "0" / "zarr.json").write_text('{"zarr_format": 3}', encoding="utf-8")
    files = ["zarr.json", "0/zarr.json", *(f"0/c/{i}" for i in range(300))]
    storage = MediaStorage(root=zarr_dir, entrypoint="zarr.json")
    info = OmeImageMetadata(
        size_x=48,
        size_y=32,
        size_c=1,
        dimension_order="CYX",
        pixel_type="uint16",
        container_format="ome_zarr",
        channel_projection=RgbProjection(channels=()),
        files=files,
    )
    media_service = Mock()
    media_service.get_ome_image_info.return_value = info
    media_service.get_media_storage.return_value = storage
    service = OmeRenderingService(media_service)
    project_id, media_id = uuid4(), uuid4()

    with patch.object(Path, "rglob", side_effect=AssertionError("should not rglob large OME-Zarr stores")):
        _, _, version_before = service._context(project_id, media_id)
        entrypoint.write_text('{"zarr_format": 3, "updated": true}', encoding="utf-8")
        _, _, version_after = service._context(project_id, media_id)

    assert version_before != version_after


@pytest.mark.parametrize("output_size", [None, (16384, 16384)])
def test_direct_render_rechecks_budget_before_opening_image(rendering, output_size):
    service, project_id, media_id, info = rendering
    selection = service.resolve_render(project_id, media_id, override=parse_channel_override("0|0:100$FFFFFF"))
    selection = replace(
        selection,
        info=info.model_copy(update={"size_x": 40000, "size_y": 30000, "pyramid_levels": []}),
        output_size=output_size,
    )
    with (
        patch.object(service, "_open_image") as open_image,
        pytest.raises(InvalidRenderSelectionError, match="working-memory budget"),
    ):
        service.render(selection)
    open_image.assert_not_called()


def test_concurrent_renders_return_identical_complete_pngs(rendering):
    service, project_id, media_id, _ = rendering
    selection = service.resolve_render(project_id, media_id, override=parse_channel_override("0|0:100$FFFFFF"))
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: service.render(selection), range(16)))
    assert len(set(results)) == 1
    with Image.open(BytesIO(results[0])) as image:
        image.load()
        assert image.size == (selection.info.size_x, selection.info.size_y)


def test_defaults_and_rendering_never_write_to_filesystem(rendering):
    service, project_id, media_id, _ = rendering
    original_open = builtins.open

    def read_only_open(file, mode="r", *args, **kwargs):
        assert not any(flag in mode for flag in "wax+"), "Rendering must not write files."
        return original_open(file, mode, *args, **kwargs)

    with (
        patch("builtins.open", side_effect=read_only_open),
        patch("io.open", side_effect=read_only_open),
        patch.object(Path, "mkdir", side_effect=AssertionError("Rendering must not create directories.")),
    ):
        service.get_channel_view(project_id, media_id)
        selection = service.resolve_render(project_id, media_id)
        content = service.render(selection)
    with Image.open(BytesIO(content)) as image:
        image.load()
        assert image.size == (selection.info.size_x, selection.info.size_y)


@pytest.mark.parametrize("max_size", [None, 29, 1])
@pytest.mark.parametrize("z,t", [(0, 0), (1, 1)])
def test_striped_render_matches_whole_plane_pixels_and_global_sampling(rendering, max_size, z, t):
    service, project_id, media_id, _ = rendering
    view = parse_channel_override("0|10:1500$FF0080,1|100:1600$00FF80,2|200:1700$8080FF")
    selection = service.resolve_render(project_id, media_id, override=view, max_size=max_size, z=z, t=t)
    with service._open_image(selection.storage) as handle:
        expected = composite_channels(
            handle.read_region(z=z, t=t, channels=[0, 1, 2], output_size=selection.output_size), view.settings
        )
    with patch("app.services.ome.rendering.PROJECTION_MAX_STRIP_HEIGHT", 2):
        content = service.render(selection)
    with Image.open(BytesIO(content)) as image:
        np.testing.assert_array_equal(np.asarray(image), expected)


@pytest.mark.parametrize("max_size", [None, 4096])
def test_4k_render_uses_bounded_strips_with_small_budget(rendering, max_size):
    service, project_id, media_id, info = rendering
    width, height = (3840, 2160) if max_size is None else (40000, 30000)
    service.media_service.get_ome_image_info.return_value = info.model_copy(
        update={"size_x": width, "size_y": height, "pyramid_levels": []}
    )
    selection = service.resolve_render(
        project_id,
        media_id,
        override=parse_channel_override("0|0:100$FF0000,1|0:100$00FF00,2|0:100$0000FF"),
        max_size=max_size,
    )
    size = selection.output_size or (width, height)
    strip_height = service._render_strip_height(size, 3)
    assert 0 < strip_height <= 256
    handle = MagicMock()
    handle.__enter__.return_value = handle

    def read_region(**kwargs):
        region = kwargs.get("output_region") or kwargs["region"]
        assert region.width * region.height <= 1024 * 1024
        assert region.height <= strip_height
        return np.zeros((3, region.height, region.width), dtype=np.uint16)

    handle.read_region.side_effect = read_region
    with patch.object(service, "_open_image", return_value=handle):
        content = service.render(selection)
    assert handle.read_region.call_count > 1
    with Image.open(BytesIO(content)) as image:
        assert image.size == size
        image.verify()


def test_wrong_render_region_shape_is_rejected(rendering):
    service, project_id, media_id, _ = rendering
    selection = service.resolve_render(project_id, media_id, override=parse_channel_override("0|0:100$FFFFFF"))
    handle = MagicMock()
    handle.__enter__.return_value = handle
    handle.read_region.return_value = np.zeros((1, 1, 1), dtype=np.uint16)
    with (
        patch.object(service, "_open_image", return_value=handle),
        pytest.raises(InvalidImageError, match="render region dimensions"),
    ):
        service.render(selection)


def test_window_channel_float32_fast_path_preserves_endpoints_and_special_values():
    uint16_plane = np.array([0, 3, 7], dtype=np.uint16)
    np.testing.assert_array_equal(window_channel(uint16_plane, 0.0, 7.0), [0, 109, 255])

    float32_plane = np.array([float("nan"), float("-inf"), 0.0, 0.5, 1.0, float("inf")], dtype=np.float32)
    np.testing.assert_array_equal(window_channel(float32_plane, 0.0, 1.0), [0, 0, 0, 127, 255, 255])

    # Tiny window indistinguishable in float32 falls back to float64 cleanly.
    narrow = np.array([1e6, 1e6 + 5e-5, 1e6 + 1e-4], dtype=np.float64)
    np.testing.assert_array_equal(window_channel(narrow, 1e6, 1e6 + 1e-4), [0, 127, 255])


def test_window_channel_narrow_high_offset_float32_window_falls_back_to_float64():
    # Bounds [1000000.01, 1000000.08] are not representable exactly in float32 (they round to
    # 1000000.0 and 1000000.0625 while span rounds to 0.07); falling back to float64 keeps
    # pixels below/above the window at 0/255 and interior values accurately scaled.
    plane = np.array([1000000.0, 1000000.0625, 1000000.125], dtype=np.float32)
    result = window_channel(plane, 1000000.01, 1000000.08)
    assert result.dtype == np.uint8
    np.testing.assert_array_equal(result, [0, 191, 255])

    # Exact float32 high-offset bounds still map endpoints cleanly on the fast path.
    exact_plane = np.array([1000000.0, 1000000.0625, 1000000.125, 1000000.25], dtype=np.float32)
    np.testing.assert_array_equal(window_channel(exact_plane, 1000000.0, 1000000.125), [0, 127, 255, 255])


def test_cached_default_view_skips_tiff_on_repeat_and_revalidation(rendering):
    base_service, project_id, media_id, _ = rendering
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    service = OmeRenderingService(base_service.media_service, cache=cache)
    try:
        with patch.object(service, "_repository", base_service._repository):
            with patch.object(service, "_open_image", wraps=service._open_image) as open_image:
                first_view = service.get_channel_view(project_id, media_id)
                second_view = service.get_channel_view(project_id, media_id)
                # Simulates GET /render 304 revalidation without a saved view.
                selection = service.resolve_render(project_id, media_id)
            assert first_view == second_view
            assert selection.etag
            assert open_image.call_count == 1

            # Mutating source file changes source_version and invalidates both handle & default view.
            storage = base_service.media_service.get_media_storage.return_value
            storage.root.write_bytes(storage.root.read_bytes() + b"\0")
            with patch.object(service, "_open_image", wraps=service._open_image) as open_image:
                refreshed = service.get_channel_view(project_id, media_id)
            assert refreshed.is_default
            assert open_image.call_count == 1
    finally:
        cache.close()


def test_concurrent_cache_misses_decode_channel_once(rendering):
    service, project_id, media_id, _ = rendering
    selection = service.resolve_render(project_id, media_id, override=parse_channel_override("0|0:100$FFFFFF"))
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    service.cache = cache
    both_missed = Barrier(2, timeout=5)
    acquire_handle = service._acquire_handle

    def acquire_after_both_misses(storage, source_version):
        both_missed.wait()
        return acquire_handle(storage, source_version)

    try:
        with acquire_handle(selection.storage, selection.source_version) as handle:
            read_region = Mock(wraps=handle.read_region)
        with (
            patch.object(handle, "read_region", read_region),
            patch.object(service, "_acquire_handle", acquire_after_both_misses),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first, second = pool.map(service.render, [selection, selection])
        assert first == second
        read_region.assert_called_once()
    finally:
        cache.close()


@pytest.mark.parametrize(
    ("rendering", "initial_reads"), [("rgb.ome.tiff", [[0, 1]]), ("xyczt.ome.tiff", [[0], [1]])], indirect=["rendering"]
)
def test_cached_pixel_planes_recomposite_without_tiff_reads(rendering, initial_reads):
    base_service, project_id, media_id, _ = rendering
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    service = OmeRenderingService(base_service.media_service, cache=cache)
    try:
        with patch.object(service, "_repository", base_service._repository):
            storage = base_service.media_service.get_media_storage.return_value
            real_handle = service._open_image(storage)
            with (
                patch.object(service, "_open_image", return_value=real_handle) as open_image,
                patch.object(real_handle, "read_region", wraps=real_handle.read_region) as read_region,
            ):
                s1 = service.resolve_render(
                    project_id, media_id, override=parse_channel_override("0|0:100$FF0000,1|0:100$00FF00")
                )
                png1 = service.render(s1)
                assert open_image.call_count == 1
                assert [call.kwargs["channels"] for call in read_region.call_args_list] == initial_reads

                # Adjusting contrast slider & color on cached channels triggers zero TIFF reads.
                s2 = service.resolve_render(
                    project_id, media_id, override=parse_channel_override("0|10:200$00FFFF,1|20:150$FFFF00")
                )
                png2 = service.render(s2)
                assert read_region.call_count == len(initial_reads)
                assert png1 != png2

                # Toggling channel 1 off still hits cache with zero TIFF reads.
                s3 = service.resolve_render(project_id, media_id, override=parse_channel_override("0|10:200$00FFFF"))
                service.render(s3)
                assert read_region.call_count == len(initial_reads)

                # Enabling channel 2 reads ONLY channel 2 from the already-open cached handle.
                s4 = service.resolve_render(
                    project_id,
                    media_id,
                    override=parse_channel_override("0|10:200$00FFFF,1|20:150$FFFF00,2|0:100$0000FF"),
                )
                service.render(s4)
                assert open_image.call_count == 1
                assert [call.kwargs["channels"] for call in read_region.call_args_list] == [*initial_reads, [2]]
    finally:
        cache.close()


@pytest.mark.parametrize("rendering", ["rgb.ome.tiff"], indirect=True)
def test_cached_plane_batches_leave_room_for_independent_cache_copies(rendering):
    service, project_id, media_id, info = rendering
    selection = service.resolve_render(
        project_id, media_id, override=parse_channel_override("0|0:100$FF0000,1|0:100$00FF00,2|0:100$0000FF")
    )
    service.cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    try:
        with service._acquire_handle(selection.storage, selection.source_version) as handle:
            expected = handle.read_region(channels=[0, 1, 2])
        with (
            patch("app.services.ome.rendering._RENDER_DECODE_RESERVE_BYTES", 0),
            patch("app.services.ome.rendering._RENDER_MEMORY_BUDGET_BYTES", 5 * expected[0].nbytes),
            patch.object(handle, "read_region", wraps=handle.read_region) as read_region,
        ):
            planes = service._load_cached_planes(selection, (info.size_x, info.size_y))
        assert [call.kwargs["channels"] for call in read_region.call_args_list] == [[0, 1], [2]]
        np.testing.assert_array_equal([planes[channel] for channel in range(3)], expected)
    finally:
        service.cache.close()


def test_load_cached_planes_bypasses_when_aggregate_channel_set_exceeds_working_budget(rendering):
    base_service, project_id, media_id, _ = rendering
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False))
    service = OmeRenderingService(base_service.media_service, cache=cache)
    try:
        storage = base_service.media_service.get_media_storage.return_value
        info = OmeImageMetadata(
            container_format="ome_tiff",
            size_x=8192,
            size_y=8192,
            size_z=1,
            size_c=4,
            size_t=1,
            dimension_order="XYCZT",
            pixel_type="uint8",
            channels=[OmeChannelInfo(index=i) for i in range(4)],
            pyramid_levels=[OmePyramidLevel(level=0, width=8192, height=8192)],
            channel_projection=RgbProjection(mode="rgb", channels=()),
        )
        selection = OmeRender(
            etag='"test"',
            storage=storage,
            info=info,
            settings=OmeChannelSettings(
                settings=[
                    OmeChannelSetting(channel=i, color="#FFFFFF", enabled=True, window_min=0, window_max=255)
                    for i in range(4)
                ]
            ),
            z=0,
            t=0,
            level=0,
            output_size=None,
            media_id=media_id,
            source_version="v1",
        )
        # 8192x8192 uint8 is 64 MiB per channel (within per-channel cap), but 4 channels = 256 MiB
        # exceeds the 128 MiB render working allowance and must bypass full-plane caching.
        with patch.object(service, "_acquire_handle") as acquire_handle:
            assert service._load_cached_planes(selection, (8192, 8192)) is None
        acquire_handle.assert_not_called()
        assert cache.pixel_cache_bytes == 0
    finally:
        cache.close()


def test_load_cached_planes_bypasses_when_channel_set_exceeds_pixel_cache_capacity(rendering):
    base_service, project_id, media_id, _ = rendering
    # Small image (4x5 uint16 = 40 B/ch); 3 channels = 120 B > 100 B cache cap -> bypass.
    cache = OmeRenderCache(
        OmeRenderCacheConfig(max_pixel_bytes=100, max_single_channel_bytes=100, enable_cleanup_thread=False)
    )
    service = OmeRenderingService(base_service.media_service, cache=cache)
    try:
        with patch.object(service, "_repository", base_service._repository):
            selection = service.resolve_render(
                project_id,
                media_id,
                override=parse_channel_override("0|0:100$FF0000,1|0:100$00FF00,2|0:100$0000FF"),
            )
            with patch.object(service, "_acquire_handle") as acquire_handle:
                assert service._load_cached_planes(selection, service._selection_size(selection)) is None
            acquire_handle.assert_not_called()
            assert cache.pixel_cache_bytes == 0
    finally:
        cache.close()


@pytest.mark.parametrize("with_cache", [False, True])
def test_render_jpeg_format_and_distinct_etag(rendering, with_cache):
    base_service, project_id, media_id, _ = rendering
    cache = OmeRenderCache(OmeRenderCacheConfig(enable_cleanup_thread=False)) if with_cache else None
    service = OmeRenderingService(base_service.media_service, cache=cache)
    try:
        with patch.object(service, "_repository", base_service._repository):
            override = parse_channel_override("0|0:100$FF0000,1|0:100$00FF00")
            png_sel = service.resolve_render(project_id, media_id, override=override, output_format="png")
            jpg_sel = service.resolve_render(project_id, media_id, override=override, output_format="jpeg")
            assert png_sel.etag != jpg_sel.etag
            jpg_bytes = service.render(jpg_sel)
            with Image.open(BytesIO(jpg_bytes)) as image:
                assert image.format == "JPEG"
                assert image.mode == "RGB"
                assert image.size == (jpg_sel.info.size_x, jpg_sel.info.size_y)
    finally:
        if cache is not None:
            cache.close()


@pytest.mark.parametrize(
    ("size_x", "size_y", "levels", "expected_level", "expected_max_size"),
    [
        (512, 384, [OmePyramidLevel(level=0, width=512, height=384)], 0, None),
        (1024, 768, [OmePyramidLevel(level=0, width=1024, height=768)], 0, None),
        (4096, 3072, [OmePyramidLevel(level=0, width=4096, height=3072)], 0, 1024),
        (
            40000,
            30000,
            [
                OmePyramidLevel(level=0, width=40000, height=30000),
                OmePyramidLevel(level=1, width=10000, height=7500),
                OmePyramidLevel(level=2, width=1250, height=937),
                OmePyramidLevel(level=3, width=625, height=468),
            ],
            2,
            1024,
        ),
    ],
)
def test_select_pyramid_level_for_target(size_x, size_y, levels, expected_level, expected_max_size):
    info = OmeImageMetadata(
        size_x=size_x,
        size_y=size_y,
        size_c=3,
        size_z=1,
        size_t=1,
        pixel_type="uint16",
        dimension_order="XYCZT",
        pyramid_levels=levels,
        channel_projection={"mode": "rgb", "channels": [{"channel": 0, "target": "red"}]},
    )
    assert OmeRenderingService._select_pyramid_level_for_target(info, target_size=1024) == (
        expected_level,
        expected_max_size,
    )


def test_render_rgb_for_plane_returns_uint8_rgb_and_level_zero_dimensions(rendering):
    service, project_id, media_id, info = rendering
    service.media_service.validate_ome_plane_selection.return_value = info
    rgb, orig_w, orig_h = service.render_rgb_for_plane(project_id, media_id, z=0, t=0, target_size=1024)
    assert rgb.dtype == np.uint8
    assert rgb.shape == (info.size_y, info.size_x, 3)
    assert (orig_w, orig_h) == (info.size_x, info.size_y)


def test_render_rgb_for_plane_clamps_and_aligns_large_planes_to_sam_target_size(rendering):
    service, project_id, media_id, _ = rendering
    # Level-0 is 40000x30000 (aspect 4:3 -> exact 1024x768 at target_size=1024), while pyramid
    # level 2 is slightly rounded (1250x936) so resolve_render(max_size=1024) yields 1024x767.
    large_info = OmeImageMetadata(
        container_format="ome_tiff",
        size_x=40000,
        size_y=30000,
        size_z=1,
        size_c=3,
        size_t=1,
        dimension_order="XYCZT",
        pixel_type="uint16",
        channels=[OmeChannelInfo(index=i) for i in range(3)],
        pyramid_levels=[
            OmePyramidLevel(level=0, width=40000, height=30000),
            OmePyramidLevel(level=1, width=10000, height=7500),
            OmePyramidLevel(level=2, width=1250, height=936),
        ],
        channel_projection=RgbProjection(mode="rgb", channels=()),
    )
    service.media_service.validate_ome_plane_selection.return_value = large_info
    storage = service.media_service.get_media_storage.return_value
    rendered_selection = OmeRender(
        etag='"test"',
        storage=storage,
        info=large_info,
        settings=OmeChannelSettings(settings=[]),
        z=0,
        t=0,
        level=2,
        output_size=(1024, 767),
        media_id=media_id,
        source_version="v1",
    )
    with (
        patch.object(service, "resolve_render", return_value=rendered_selection) as resolve_render,
        patch.object(service, "_render_rgb_array", return_value=np.zeros((767, 1024, 3), dtype=np.uint8)),
    ):
        rgb, orig_w, orig_h = service.render_rgb_for_plane(project_id, media_id, z=0, t=0, target_size=1024)

    resolve_render.assert_called_once_with(project_id, media_id, z=0, t=0, level=2, max_size=1024)
    assert rgb.dtype == np.uint8
    assert rgb.shape == (768, 1024, 3)
    assert (orig_w, orig_h) == (40000, 30000)


def test_uncached_png_stream_releases_cached_handle_lock_between_chunks(rendering):
    base_service, project_id, media_id, info = rendering
    # Disable pixel cache while keeping handle cache enabled so PNG streaming uses the uncached fallback.
    cache = OmeRenderCache(OmeRenderCacheConfig(max_pixel_bytes=0, enable_cleanup_thread=False))
    service = OmeRenderingService(base_service.media_service, cache=cache)
    rng = np.random.default_rng(42)
    width, height = 512, 512
    noise = rng.integers(0, 65536, size=(1, height, width), dtype=np.uint16)
    base_service.media_service.get_ome_image_info.return_value = info.model_copy(
        update={
            "size_x": width,
            "size_y": height,
            "pyramid_levels": [OmePyramidLevel(level=0, width=width, height=height)],
        }
    )

    handle = MagicMock()
    handle.__enter__.return_value = handle
    handle.chunk_height.return_value = 256
    handle.read_region.side_effect = lambda **kwargs: noise[
        :, kwargs["region"].y : kwargs["region"].y + kwargs["region"].height, :
    ]
    try:
        with (
            patch.object(service, "_repository", base_service._repository),
            patch.object(service, "_open_image", return_value=handle) as open_image,
        ):
            selection = service.resolve_render(
                project_id, media_id, override=parse_channel_override("0|0:65535$FFFFFF")
            )
            stream = service.stream_render(selection)
            first_chunk = next(stream)
            assert first_chunk.startswith(b"\x89PNG\r\n\x1a\n")
            # Confirm the stream is genuinely suspended mid-image before reading the second strip.
            assert handle.read_region.call_count == 1

            # While stream is paused at yield, a competing render on the same TIFF must not block on the handle lock.
            with ThreadPoolExecutor(max_workers=1) as executor:
                competing_png = executor.submit(service.render, selection).result(timeout=2.0)

            streamed_png = first_chunk + b"".join(stream)
            assert open_image.call_count == 1
            assert streamed_png == competing_png
            with Image.open(BytesIO(streamed_png)) as image:
                assert image.size == (width, height)
    finally:
        cache.close()


def test_uncached_png_stream_reuses_single_private_handle_when_handle_cache_disabled(rendering):
    base_service, project_id, media_id, info = rendering
    cache = OmeRenderCache(OmeRenderCacheConfig(max_handles=0, max_pixel_bytes=0, enable_cleanup_thread=False))
    service = OmeRenderingService(base_service.media_service, cache=cache)
    width, height = 512, 512
    base_service.media_service.get_ome_image_info.return_value = info.model_copy(
        update={
            "size_x": width,
            "size_y": height,
            "pyramid_levels": [OmePyramidLevel(level=0, width=width, height=height)],
        }
    )

    handle = MagicMock()
    handle.__enter__.return_value = handle
    handle.chunk_height.return_value = 256
    handle.read_region.side_effect = lambda **kwargs: np.zeros(
        (1, kwargs["region"].height, kwargs["region"].width), dtype=np.uint16
    )
    try:
        with (
            patch.object(service, "_repository", base_service._repository),
            patch.object(service, "_open_image", return_value=handle) as open_image,
        ):
            selection = service.resolve_render(
                project_id, media_id, override=parse_channel_override("0|0:65535$FFFFFF")
            )
            png_bytes = service.render(selection)
        assert open_image.call_count == 1
        assert handle.read_region.call_count == 2
        with Image.open(BytesIO(png_bytes)) as image:
            assert image.size == (width, height)
    finally:
        cache.close()


@pytest.mark.parametrize(
    ("strip_height", "total_height", "chunk_height", "expected"),
    [
        # Exact divisors that reduce chunk-boundary straddling are preserved.
        (174, 6000, 256, 128),
        (300, 6000, 512, 256),
        (256, 4096, 128, 256),
        # Prime or semi-prime single-strip TIFFs must NOT collapse to 1- or 2-row strips.
        (512, 4099, 4099, 512),
        (512, 4106, 4106, 512),
        (512, 10_000_019, 10_000_019, 512),
        # Divisors that would increase total chunk decodes (1/128 > 1/180 + 1/512) fall back to strip_height.
        (180, 5120, 512, 180),
    ],
)
def test_align_strip_height_avoids_decode_amplification_on_large_chunks(
    strip_height: int,
    total_height: int,
    chunk_height: int,
    expected: int,
) -> None:
    assert (
        OmeRenderingService._align_strip_height(
            strip_height,
            total_height,
            chunk_height,
            downsampled=False,
        )
        == expected
    )
