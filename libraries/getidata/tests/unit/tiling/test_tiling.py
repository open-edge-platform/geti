import numpy as np
import polars as pl
import pytest

from getidata.dataset import AttributeInfo
from getidata.fields import (
    TileInfo,
    bbox_field,
    image_field,
    image_info_field,
    instance_mask_field,
    label_field,
    mask_field,
    polygon_field,
    tile_field,
)
from getidata.schema import Schema
from getidata.tiling.tiler_registry import (
    AttributeSpec,
    TilingConfig,
    TilingTransform,
    _apply_tiling,
    _calculate_tiles,
    _create_tiling_plan,
    _TilingTransformFactory,
    create_tiling_transform,
)


@pytest.fixture
def sample_schema():
    return Schema(
        attributes={
            "image": AttributeInfo(type=np.ndarray, field=image_field(pl.UInt8())),
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
        }
    )


@pytest.fixture
def sample_df():
    # Create sample image data
    image1 = np.zeros((100, 100, 3), dtype=np.uint8)
    image2 = np.ones((200, 150, 3), dtype=np.uint8)

    # Flatten images and get shapes
    flat_image1 = image1.reshape(-1)
    flat_image2 = image2.reshape(-1)
    shape1 = list(image1.shape)
    shape2 = list(image2.shape)

    # Create sample image info
    info1 = {"height": 100, "width": 100}
    info2 = {"height": 200, "width": 150}

    # Create DataFrame with explicit schema
    return pl.DataFrame(
        {
            "image": [flat_image1, flat_image2],
            "image_shape": [shape1, shape2],
            "image_info": [info1, info2],
        },
        schema={
            "image": pl.List(pl.UInt8()),
            "image_shape": pl.List(pl.Int32()),
            "image_info": pl.Struct(
                [
                    pl.Field("height", pl.Int32()),
                    pl.Field("width", pl.Int32()),
                ]
            ),
        },
    )


def test_calculate_tiles(sample_df):
    config = TilingConfig(tile_width=50, tile_height=50)

    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "tile": AttributeInfo(type=dict, field=tile_field()),
        }
    )

    # Create specs from schema
    image_info_spec = AttributeSpec(name="image_info", field=schema.attributes["image_info"].field)
    tile_info_spec = AttributeSpec(name="tile", field=schema.attributes["tile"].field)

    # Calculate tiles
    tiles_df = _calculate_tiles(sample_df, config, image_info_spec, tile_info_spec, 0)

    # Check that we have the right number of tiles
    # First image (100x100) should have 4 tiles (2x2 grid)
    # Second image (200x150) should have 12 tiles (4x3 grid)
    assert len(tiles_df) == 16

    # Verify tile parameters
    tiles = [TileInfo(**row["tile"]) for row in tiles_df.to_dicts()]

    # Check first image tiles
    first_image_tiles = tiles[:4]
    for tile in first_image_tiles:
        assert tile.width <= 50
        assert tile.height <= 50
        assert tile.x % 50 == 0
        assert tile.y % 50 == 0

    # Check second image tiles
    second_image_tiles = tiles[4:]
    for tile in second_image_tiles:
        assert tile.width <= 50
        assert tile.height <= 50
        assert tile.x % 50 == 0
        assert tile.y % 50 == 0


def test_apply_tiling(sample_df, sample_schema):
    config = TilingConfig(tile_width=50, tile_height=50)

    # Apply tiling
    plan = _create_tiling_plan(sample_schema, config)
    result_df, result_fields = _apply_tiling(sample_df, None, plan, ["image", "image_info"])

    # Check the generated fields
    assert result_fields == {"image", "image_info"}

    # Check DataFrame
    assert "tile" in result_df.columns
    assert "image_info" in result_df.columns
    assert "image" in result_df.columns
    assert len(result_df) == 16  # Same as test_calculate_tiles

    # Check image info field values
    for row in result_df.iter_rows(named=True):
        tile_info = row["image_info"]
        # Each tile should have dimensions <= config size
        assert tile_info["width"] <= config.tile_width
        assert tile_info["height"] <= config.tile_height
        # Should track original image
        assert "source_sample_idx" in tile_info


def test_tiling_with_overlap(sample_df, sample_schema):
    config = TilingConfig(tile_width=50, tile_height=50, overlap_x=0.2, overlap_y=0.2)

    # Apply tiling
    plan = _create_tiling_plan(sample_schema, config)
    result_df, _ = _apply_tiling(sample_df, None, plan, [])

    # Convert tile data to TileInfo objects
    tiles = [TileInfo(**row["tile"]) for row in result_df.to_dicts()]

    # Check overlap between adjacent tiles
    for i in range(len(tiles) - 1):
        tile = tiles[i]
        next_tile = tiles[i + 1]

        # If tiles are from the same row
        if tile.source_sample_idx == next_tile.source_sample_idx and tile.y == next_tile.y:
            overlap = ((tile.x + tile.width) - next_tile.x) / tile.width
            assert overlap == config.overlap_x

        # If tiles are from the same column
        elif tile.source_sample_idx == next_tile.source_sample_idx and tile.x == next_tile.x:
            overlap = ((tile.y + tile.height) - next_tile.y) / tile.height
            assert overlap == config.overlap_y


def test_invalid_schema():
    # Create schema without image info
    invalid_schema = Schema(
        attributes={
            "image": AttributeInfo(type=np.ndarray, field=image_field(pl.UInt8())),
        }
    )

    pl.DataFrame({"image": [np.zeros((100, 100, 3)).flatten()], "image_shape": [(100, 100, 3)]})
    config = TilingConfig(tile_width=50, tile_height=50)

    # Should raise error due to missing ImageInfoField
    with pytest.raises(ValueError, match="Schema must contain an ImageInfoField"):
        _create_tiling_plan(invalid_schema, config)


def test_mask_tiling():
    # Create schema with both types of masks
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "segmentation": AttributeInfo(type=np.ndarray, field=mask_field()),
            "instances": AttributeInfo(type=list, field=instance_mask_field()),
        }
    )

    # Create sample data
    # Semantic segmentation: 100x100 with two classes (0 and 1)
    semantic_mask = np.zeros((100, 100), dtype=np.int32)
    semantic_mask[25:75, 25:75] = 1  # Class 1 square in middle

    # Instance segmentation: 2 instances x 100 x 100
    instances = np.zeros((2, 100, 100), dtype=bool)
    instances[0, 20:70, 20:70] = True  # Large instance in middle
    instances[1, 80:90, 80:90] = True  # Small instance in corner

    df = pl.DataFrame(
        {
            "image_info": [
                {"width": 100, "height": 100},
            ],
            "segmentation": semantic_mask.reshape(1, -1),
            "segmentation_shape": [semantic_mask.shape],
            "instances": instances.reshape(1, -1),
            "instances_shape": [instances.shape],
        }
    )

    # Configure tiling to create 50x50 tiles
    config = TilingConfig(tile_width=50, tile_height=50)

    # Apply tiling
    plan = _create_tiling_plan(schema, config)
    result_df, _ = _apply_tiling(df, None, plan, ["segmentation", "instances"])

    # There should be 4 tiles (2x2 grid)
    assert len(result_df) == 4

    # Check first tile (top-left)

    # Check semantic segmentation tile
    assert result_df[0, "segmentation"].shape == (50 * 50,)
    assert tuple(result_df[0, "segmentation_shape"]) == (50, 50)
    assert np.any(result_df[0, "segmentation"].to_numpy() == 1)  # Should contain class 1

    # Check instance segmentation tile
    # Only instance 0 (bbox 20-70) overlaps the top-left tile; the corner
    # instance 1 (bbox 80-90) is filtered out to stay aligned with boxes/labels.
    assert result_df[0, "instances"].shape == (1 * 50 * 50,)
    assert tuple(result_df[0, "instances_shape"]) == (1, 50, 50)
    instances = result_df[0, "instances"].reshape((1, 50, 50)).to_numpy()
    assert np.any(instances[0])

    # Check last tile (bottom-right)

    # Check semantic segmentation tile
    assert result_df[3, "segmentation"].shape == (50 * 50,)
    assert tuple(result_df[3, "segmentation_shape"]) == (50, 50)
    assert np.any(result_df[3, "segmentation"].to_numpy() == 1)  # Should contain class 1

    # Check instance segmentation tile
    # Both instances overlap the bottom-right tile, so both are kept.
    assert result_df[3, "instances"].shape == (2 * 50 * 50,)
    assert tuple(result_df[3, "instances_shape"]) == (2, 50, 50)
    instances = result_df[3, "instances"].reshape((2, 50, 50)).to_numpy()
    assert np.any(instances[0])  # First (large) instance spans all tiles, so present here
    assert np.any(instances[1])  # Second (small corner) instance present only in this tile


def test_bbox_tiling():
    # Create schema with bounding boxes
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
        }
    )

    polars_schema = schema.attributes["image_info"].field.to_polars_schema("image_info")
    polars_schema.update(schema.attributes["bboxes"].field.to_polars_schema("bboxes"))

    # Create sample data with bounding boxes
    df = pl.DataFrame(
        {
            "image_info": [
                {"width": 100, "height": 100},
            ],
            "bboxes": [
                [
                    # Box that spans tiles
                    [20, 20, 80, 80],
                    # Box entirely in top-right tile
                    [60, 10, 90, 40],
                    # Box outside any tile (at overlap)
                    [48, 48, 52, 52],
                ]
            ],
        },
        schema=polars_schema,
    )

    # Configure tiling to create 50x50 tiles
    config = TilingConfig(tile_width=50, tile_height=50)

    # Apply tiling
    plan = _create_tiling_plan(schema, config, threshold_drop_ann=0.0)
    result_df, _ = _apply_tiling(df, None, plan, ["bboxes"])

    # There should be 4 tiles (2x2 grid)
    assert len(result_df) == 4

    # Check first tile (top-left, 0,0,50,50)
    assert len(result_df[0, "bboxes"]) == 2  # All original boxes except one
    assert (result_df[0, "bboxes"][0] == [20, 20, 50, 50]).all()
    assert (result_df[0, "bboxes"][1] == [48, 48, 50, 50]).all()

    # Check second tile (top-right, 50,0,100,50)
    assert len(result_df[1, "bboxes"]) == 3  # All original boxes
    assert (result_df[1, "bboxes"][0] == [0, 20, 30, 50]).all()  # Clipped and offset
    assert (result_df[1, "bboxes"][1] == [10, 10, 40, 40]).all()  # Offset from tile origin
    assert (result_df[1, "bboxes"][2] == [0, 48, 2, 50]).all()  # Clipped and offset


def test_include_full_image_adds_one_tile_with_all_annotations():
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
        }
    )
    polars_schema = schema.attributes["image_info"].field.to_polars_schema("image_info")
    polars_schema.update(schema.attributes["bboxes"].field.to_polars_schema("bboxes"))
    df = pl.DataFrame(
        {"image_info": [{"width": 100, "height": 100}], "bboxes": [[[20, 20, 80, 80], [60, 10, 90, 40]]]},
        schema=polars_schema,
    )

    config = TilingConfig(tile_width=50, tile_height=50, include_full_image=True)
    plan = _create_tiling_plan(schema, config, threshold_drop_ann=0.5)
    result_df, _ = _apply_tiling(df, None, plan, ["bboxes"])

    # 2x2 regular tiles, then one tile covering the whole image.
    assert len(result_df) == 5
    full_tile = result_df[4, "tile"]
    assert (full_tile["x"], full_tile["y"], full_tile["width"], full_tile["height"]) == (0, 0, 100, 100)
    np.testing.assert_array_equal(result_df[4, "bboxes"].to_numpy(), [[20, 20, 80, 80], [60, 10, 90, 40]])


def test_polygon_and_label_tiling():
    # Create schema with both polygon and label fields
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "polygons": AttributeInfo(type=list, field=polygon_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
        }
    )

    # Create sample data with image info, polygons and labels
    df = pl.DataFrame(
        {
            "image_info": [
                {"width": 100, "height": 100},
            ],
            "polygons": [
                [
                    # Two polygons: one that will intersect tile, one that won't
                    [[25, 25], [75, 25], [75, 75], [25, 75], [25, 25]],  # Square in middle
                    [[80, 80], [90, 80], [90, 90], [80, 90], [80, 80]],  # Square in corner
                ]
            ],
            "labels": [["cat", "dog"]],  # One label per polygon
        }
    )

    # Configure tiling to create 50x50 tiles
    config = TilingConfig(tile_width=50, tile_height=50)

    # Apply tiling
    plan = _create_tiling_plan(schema, config, threshold_drop_ann=0.1)
    result_df, _ = _apply_tiling(df, None, plan, ["polygons", "labels"])

    # There should be 4 tiles (2x2 grid)
    assert len(result_df) == 4

    # Check first tile (top-left, should contain part of first polygon)
    assert len(result_df[0, "polygons"]) == 1  # One entry for the original polygon
    assert len(result_df[0, "labels"]) == 1  # One entry for the original label
    assert result_df[0, "labels"][0] == "cat"  # First label kept

    # Check last tile (bottom-right, should contain second polygon)
    assert len(result_df[3, "polygons"]) == 2
    assert len(result_df[3, "labels"]) == 2
    assert result_df[3, "labels"][0] == "cat"  # First label kept
    assert result_df[3, "labels"][1] == "dog"  # Second label kept


def test_create_tiling_transform_returns_module_level_callable():
    """The returned factory should be an instance of the module-level class,
    not a local closure, so it can be pickled by reference."""
    factory = create_tiling_transform(TilingConfig(tile_width=50, tile_height=50))

    assert isinstance(factory, _TilingTransformFactory)
    # Module-level qualname (no ``<locals>``) is what enables pickle-by-reference.
    assert "<locals>" not in type(factory).__qualname__
    assert type(factory).__module__ == create_tiling_transform.__module__


def test_create_tiling_transform_factory_stores_config():
    """The factory should retain the config and threshold it was created with."""
    config = TilingConfig(tile_width=64, tile_height=32, overlap_x=0.1, overlap_y=0.2)
    factory = create_tiling_transform(config, threshold_drop_ann=0.5)

    assert factory.config == config
    assert factory.threshold_drop_ann == 0.5


def test_create_tiling_transform_factory_is_picklable():
    """The factory returned by ``create_tiling_transform`` must pickle by reference."""
    import pickle

    config = TilingConfig(tile_width=50, tile_height=50, overlap_x=0.25, overlap_y=0.0)
    factory = create_tiling_transform(config, threshold_drop_ann=0.3)
    restored = pickle.loads(pickle.dumps(factory))

    assert isinstance(restored, _TilingTransformFactory)
    assert restored.config == config
    assert restored.threshold_drop_ann == 0.3


def test_tiling_factory_builds_transform_after_unpickling(sample_df, sample_schema):
    """A round-tripped factory should still build a working TilingTransform."""
    import pickle

    from getidata.transform import IdentityTransform

    config = TilingConfig(tile_width=50, tile_height=50)
    factory = pickle.loads(pickle.dumps(create_tiling_transform(config)))
    transform = factory(IdentityTransform(sample_df, sample_schema))

    assert isinstance(transform, TilingTransform)
    assert len(transform) == 16  # matches test_apply_tiling


def _bbox_tiler_keep(x1, y1, x2, y2, tx, ty, tw, th):
    """Reference reimplementation of ``BboxTiler``'s keep criterion."""
    return (x2 > tx) and (x1 < tx + tw) and (y2 > ty) and (y1 < ty + th)


def _mask_from_box(x1, y1, x2, y2, h=100, w=100):
    m = np.zeros((h, w), dtype=np.uint8)
    m[y1:y2, x1:x2] = 1
    return m


def test_instance_intersects_tile_drops_empty_mask():
    """An all-zero instance mask has no bounding box and is never kept."""
    from getidata.tiling.tilers import _boxes_intersect_tile, _instance_bounding_boxes

    instances = np.zeros((1, 100, 100), dtype=np.uint8)
    boxes = _instance_bounding_boxes(instances)
    # Empty mask yields a degenerate (0, 0, 0, 0) box.
    assert boxes.tolist() == [[0, 0, 0, 0]]
    assert _boxes_intersect_tile(boxes, 0, 0, 50, 50).tolist() == [False]


@pytest.mark.parametrize(
    ("box", "tile"),
    [
        ((10, 10, 40, 40), (0, 0, 50, 50)),  # fully inside
        ((45, 45, 60, 60), (0, 0, 50, 50)),  # straddles bottom-right corner
        ((49, 49, 55, 55), (0, 0, 50, 50)),  # 1px overlap in the tile
        ((60, 60, 90, 90), (50, 50, 50, 50)),  # inside the second tile
        ((50, 10, 70, 30), (0, 0, 50, 50)),  # touches right edge (x1==tile_x2) -> dropped
        ((10, 10, 40, 40), (50, 0, 50, 50)),  # left of the second tile -> dropped
    ],
)
def test_instance_intersects_tile_matches_bbox_tiler(box, tile):
    """The mask-derived keep decision equals the box-based ``BboxTiler`` decision."""
    from getidata.tiling.tilers import _boxes_intersect_tile, _instance_bounding_boxes

    x1, y1, x2, y2 = box
    tx, ty, tw, th = tile
    mask = _mask_from_box(x1, y1, x2, y2)[None]  # (1, H, W)
    boxes = _instance_bounding_boxes(mask)
    # The rasterised mask's exclusive bbox equals (x1, y1, x2, y2) for an axis-aligned rectangle.
    assert boxes.tolist() == [[x1, y1, x2, y2]]
    expected = _bbox_tiler_keep(x1, y1, x2, y2, tx, ty, tw, th)
    assert bool(_boxes_intersect_tile(boxes, tx, ty, tw, th)[0]) is expected


def test_instance_bounding_boxes_caches_multiple_instances():
    """Bounding boxes are derived once for a whole instance stack (vectorized)."""
    from getidata.tiling.tilers import _boxes_intersect_tile, _instance_bounding_boxes

    stack = np.stack(
        [
            _mask_from_box(10, 10, 40, 40),
            np.zeros((100, 100), dtype=np.uint8),  # empty -> degenerate box
            _mask_from_box(60, 60, 90, 90),
        ]
    )
    boxes = _instance_bounding_boxes(stack)
    assert boxes.tolist() == [[10, 10, 40, 40], [0, 0, 0, 0], [60, 60, 90, 90]]
    # A single tile check keeps only the first instance for the top-left tile.
    assert _boxes_intersect_tile(boxes, 0, 0, 50, 50).tolist() == [True, False, False]
    assert _boxes_intersect_tile(boxes, 50, 50, 50, 50).tolist() == [False, False, True]


def test_last_image_cache_reuses_and_evicts():
    """The single-slot cache reuses within an image and evicts on image change.

    Tiles are generated grouped by source image, so caching only the last seen
    image captures all reuse while keeping memory bounded to one image.
    """
    from getidata.tiling.tilers import _LastImageCache

    cache: _LastImageCache[str] = _LastImageCache()
    calls = []

    def factory(tag: str):
        def _make() -> str:
            calls.append(tag)
            return tag

        return _make

    # First access for image 0 computes.
    assert cache.get(0, factory("img0-a")) == "img0-a"
    # Repeated access for the same image reuses the cached value (no recompute).
    assert cache.get(0, factory("img0-b")) == "img0-a"
    # Moving to a new image evicts the previous entry and recomputes.
    assert cache.get(1, factory("img1")) == "img1"
    # Returning to image 0 is a miss (single slot only holds the last image).
    assert cache.get(0, factory("img0-c")) == "img0-c"

    assert calls == ["img0-a", "img1", "img0-c"]


@pytest.mark.parametrize("threshold", [0.0, 0.5])
@pytest.mark.parametrize("mask_dtype", [pl.Boolean(), pl.UInt8()])
def test_instance_mask_tiling_stays_aligned_with_bboxes_and_labels(threshold, mask_dtype):
    """Instance masks must be filtered in sync with bboxes and labels.

    Regression test: previously ``InstanceMaskTiler`` kept an entry for every
    source instance in every tile while ``BboxTiler``/``LabelTiler`` pruned
    non-overlapping instances, leaving ``len(masks) != len(bboxes) == len(labels)``.
    """
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
            "instances": AttributeInfo(type=list, field=instance_mask_field(dtype=mask_dtype)),
        }
    )

    size = 200
    # Instances placed to fully-contain, straddle, and sit outside tile boundaries at 100.
    specs = [(10, 10, 40, 40), (90, 90, 110, 110), (150, 20, 180, 60), (95, 150, 140, 190)]

    def inst(x1, y1, x2, y2):
        m = np.zeros((size, size), dtype=bool)
        m[y1:y2, x1:x2] = True
        return m

    instances = np.stack([inst(*s) for s in specs])
    bboxes = [[float(v) for v in s] for s in specs]

    polars_schema = schema.attributes["image_info"].field.to_polars_schema("image_info")
    polars_schema.update(schema.attributes["bboxes"].field.to_polars_schema("bboxes"))

    df = pl.DataFrame(
        {
            "image_info": [{"width": size, "height": size}],
            "bboxes": [bboxes],
            "labels": [["a", "b", "c", "a"]],
            "instances": instances.reshape(1, -1),
            "instances_shape": [list(instances.shape)],
        },
        schema={
            **polars_schema,
            "labels": pl.List(pl.Utf8()),
            "instances": pl.List(mask_dtype),
            "instances_shape": pl.List(pl.Int32()),
        },
    )

    config = TilingConfig(tile_width=100, tile_height=100)
    plan = _create_tiling_plan(schema, config, threshold_drop_ann=threshold)
    result_df, _ = _apply_tiling(df, None, plan, ["bboxes", "labels", "instances"])

    assert len(result_df) == 4
    for i in range(len(result_df)):
        n_boxes = len(result_df[i, "bboxes"])
        n_labels = len(result_df[i, "labels"])
        n_masks = result_df[i, "instances_shape"][0]
        assert n_boxes == n_labels == n_masks, f"tile {i}: boxes={n_boxes} labels={n_labels} masks={n_masks}"
        tile = result_df[i, "tile"]
        x, y, width, height = (tile[k] for k in ("x", "y", "width", "height"))
        expected = []
        for j, (x1, y1, x2, y2) in enumerate(specs):
            intersection = max(0, min(x2, x + width) - max(x1, x)) * max(0, min(y2, y + height) - max(y1, y))
            if intersection > 0 and intersection >= threshold * (x2 - x1) * (y2 - y1):
                expected.append(instances[j, y : y + height, x : x + width])
        actual = np.asarray(result_df[i, "instances"]).reshape(n_masks, height, width)
        np.testing.assert_array_equal(actual, np.asarray(expected).reshape(n_masks, height, width))


@pytest.mark.parametrize(("threshold", "expected"), [(0.0, 1), (0.5, 1), (0.5001, 0), (1.0, 0)])
def test_box_threshold_includes_annotations_at_the_boundary(threshold, expected):
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
        }
    )
    df = pl.DataFrame(
        {
            "image_info": [{"width": 20, "height": 10}],
            "bboxes": [[[8.0, 1.0, 12.0, 5.0]]],
            "labels": [["object"]],
        },
        schema={
            **schema.attributes["image_info"].field.to_polars_schema("image_info"),
            **schema.attributes["bboxes"].field.to_polars_schema("bboxes"),
            "labels": pl.List(pl.Utf8()),
        },
    )
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=10, tile_height=10), threshold_drop_ann=threshold)
    result, _ = _apply_tiling(df, None, plan, {"bboxes", "labels"})
    assert len(result[0, "bboxes"]) == len(result[0, "labels"]) == expected


def test_instance_masks_without_boxes_keep_labels_aligned():
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
            "instances": AttributeInfo(type=list, field=instance_mask_field()),
        }
    )
    masks = np.zeros((2, 20, 20), dtype=bool)
    masks[0, 0:5, 0:5] = True
    masks[1, 15:20, 15:20] = True
    df = pl.DataFrame(
        {
            "image_info": [{"width": 20, "height": 20}],
            "labels": [["first", "second"]],
            "instances": [masks.reshape(-1)],
            "instances_shape": [list(masks.shape)],
        },
        schema={
            **schema.attributes["image_info"].field.to_polars_schema("image_info"),
            "labels": pl.List(pl.Utf8()),
            "instances": pl.List(pl.Boolean()),
            "instances_shape": pl.List(pl.Int32()),
        },
    )
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=10, tile_height=10), threshold_drop_ann=0.5)
    result, _ = _apply_tiling(df, None, plan, {"labels", "instances"})
    assert [row.to_list() for row in result["labels"]] == [["first"], [], [], ["second"]]
    assert [shape[0] for shape in result["instances_shape"]] == [1, 0, 0, 1]


def test_empty_instance_masks_and_boxes_are_tiled():
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
            "instances": AttributeInfo(type=list, field=instance_mask_field()),
        }
    )
    df = pl.DataFrame(
        {
            "image_info": [{"width": 20, "height": 20}],
            "bboxes": [[]],
            "labels": [[]],
            "instances": [[]],
            "instances_shape": [[0, 20, 20]],
        },
        schema={
            **schema.attributes["image_info"].field.to_polars_schema("image_info"),
            **schema.attributes["bboxes"].field.to_polars_schema("bboxes"),
            "labels": pl.List(pl.Utf8()),
            "instances": pl.List(pl.Boolean()),
            "instances_shape": pl.List(pl.Int32()),
        },
    )
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=10, tile_height=10), threshold_drop_ann=0.5)
    result, _ = _apply_tiling(df, None, plan, {"bboxes", "labels", "instances"})
    assert len(result) == 4
    assert all(len(row) == 0 for row in result["bboxes"])
    assert all(len(row) == 0 for row in result["labels"])
    assert all(shape[0] == 0 for shape in result["instances_shape"])


def test_instance_masks_follow_combined_box_and_polygon_keep_flags():
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
            "polygons": AttributeInfo(type=list, field=polygon_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
            "instances": AttributeInfo(type=list, field=instance_mask_field()),
        }
    )
    masks = np.zeros((2, 20, 20), dtype=bool)
    masks[0, 1:5, 1:5] = True
    masks[1, 0:2, 8:10] = True
    masks[1, 0:10, 10:12] = True
    df = pl.DataFrame(
        {
            "image_info": [{"width": 20, "height": 20}],
            "bboxes": [[[1.0, 1.0, 5.0, 5.0], [8.0, 0.0, 12.0, 10.0]]],
            "polygons": [
                [
                    [[1.0, 1.0], [5.0, 1.0], [5.0, 5.0], [1.0, 5.0], [1.0, 1.0]],
                    [[8.0, 0.0], [12.0, 0.0], [12.0, 10.0], [10.0, 10.0], [10.0, 2.0], [8.0, 2.0], [8.0, 0.0]],
                ]
            ],
            "labels": [["first", "second"]],
            "instances": [masks.reshape(-1)],
            "instances_shape": [list(masks.shape)],
        },
        schema={
            **schema.attributes["image_info"].field.to_polars_schema("image_info"),
            **schema.attributes["bboxes"].field.to_polars_schema("bboxes"),
            **schema.attributes["polygons"].field.to_polars_schema("polygons"),
            "labels": pl.List(pl.Utf8()),
            "instances": pl.List(pl.Boolean()),
            "instances_shape": pl.List(pl.Int32()),
        },
    )
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=10, tile_height=10), threshold_drop_ann=0.5)
    result, _ = _apply_tiling(df, None, plan, {"bboxes", "polygons", "labels", "instances"})
    assert result[0, "labels"].to_list() == ["first"]
    assert len(result[0, "bboxes"]) == len(result[0, "polygons"]) == result[0, "instances_shape"][0] == 1
    np.testing.assert_array_equal(np.asarray(result[0, "instances"]).reshape(1, 10, 10), masks[:1, :10, :10])


@pytest.mark.parametrize("eager_boxes", [False, True])
def test_tiling_requests_related_lazy_fields_before_filtering(eager_boxes):
    from getidata.transform import IdentityTransform

    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
            "instances": AttributeInfo(type=list, field=instance_mask_field()),
        }
    )
    mask = np.ones((1, 10, 10), dtype=bool)
    df = pl.DataFrame(
        {
            "image_info": [{"width": 10, "height": 10}],
            "bboxes": [[[0.0, 0.0, 10.0, 10.0]]],
            "labels": [["object"]],
            "instances": [mask.reshape(-1)],
            "instances_shape": [list(mask.shape)],
        },
        schema={
            **schema.attributes["image_info"].field.to_polars_schema("image_info"),
            **schema.attributes["bboxes"].field.to_polars_schema("bboxes"),
            "labels": pl.List(pl.Utf8()),
            "instances": pl.List(pl.Boolean()),
            "instances_shape": pl.List(pl.Int32()),
        },
    )

    class SelectiveParent(IdentityTransform):
        def __init__(self, data, data_schema):
            super().__init__(data, data_schema)
            self.requested = set()

        def get_lazy_attributes(self):
            return {"instances"} if eager_boxes else {"bboxes", "labels", "instances"}

        def apply(self, _):
            fields = _
            self.requested.update(fields)
            columns = set().union(*(self.schema.get_required_columns(field) for field in fields))
            return self._df.select(sorted(columns))

    parent = SelectiveParent(df, schema)
    transform = create_tiling_transform(TilingConfig(tile_width=10, tile_height=10), 0.5)(parent)
    assert "instances" not in parent.requested
    if not eager_boxes:
        transform.apply(["bboxes"])
        assert "instances" not in parent.requested
    result = transform.apply(["instances"])
    assert len(result[0, "bboxes"]) == len(result[0, "labels"]) == result[0, "instances_shape"][0] == 1


def test_sliced_lazy_instance_masks_follow_filtered_boxes():
    from getidata.transform import IdentityTransform

    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float64())),
            "labels": AttributeInfo(type=list, field=label_field(is_list=True)),
            "instances": AttributeInfo(type=list, field=instance_mask_field()),
        }
    )
    masks = np.zeros((2, 20, 20), dtype=bool)
    masks[0, 1:5, 1:5] = True
    masks[1, 8:12, 8:12] = True
    df = pl.DataFrame(
        {
            "image_info": [{"width": 20, "height": 20}] * 2,
            "bboxes": [[[1.0, 1.0, 5.0, 5.0], [8.0, 8.0, 12.0, 12.0]]] * 2,
            "labels": [["first", "second"]] * 2,
            "instances": [masks.reshape(-1)] * 2,
            "instances_shape": [list(masks.shape)] * 2,
        },
        schema={
            **schema.attributes["image_info"].field.to_polars_schema("image_info"),
            **schema.attributes["bboxes"].field.to_polars_schema("bboxes"),
            "labels": pl.List(pl.Utf8()),
            "instances": pl.List(pl.Boolean()),
            "instances_shape": pl.List(pl.Int32()),
        },
    )

    class SelectiveParent(IdentityTransform):
        def get_lazy_attributes(self):
            return {"instances"}

        def apply(self, _):
            columns = set().union(*(self.schema.get_required_columns(field) for field in _))
            return self._df.select(sorted(columns))

        def slice(self, offset, length=None):
            return SelectiveParent(self._df.slice(offset, length), self.schema)

    transform = create_tiling_transform(TilingConfig(tile_width=10, tile_height=10), 0.5)(SelectiveParent(df, schema))
    tile = transform.slice(4, 1).apply(["instances"])
    assert tile[0, "labels"].to_list() == ["first"]
    assert len(tile[0, "bboxes"]) == tile[0, "instances_shape"][0] == 1
    np.testing.assert_array_equal(np.asarray(tile[0, "instances"]).reshape(1, 10, 10), masks[:1, :10, :10])


def test_bbox_tiling_image_without_annotations_and_threshold():
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float32())),
        }
    )
    polars_schema = schema.attributes["image_info"].field.to_polars_schema("image_info")
    polars_schema.update(schema.attributes["bboxes"].field.to_polars_schema("bboxes"))
    df = pl.DataFrame(
        {
            "image_info": [{"width": 100, "height": 50}, {"width": 100, "height": 50}],
            "bboxes": [[], [[40, 10, 60, 30]]],  # first image has no boxes; second box is split 50/50 by the cut
        },
        schema=polars_schema,
    )
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=50, tile_height=50), threshold_drop_ann=0.6)
    result_df, _ = _apply_tiling(df, None, plan, ["bboxes"])

    assert len(result_df) == 4  # 2 tiles per image
    assert result_df[0, "bboxes"].to_list() == [] and result_df[1, "bboxes"].to_list() == []
    # 10 of 20 px visible = 50% < 60%: the box is dropped from both tiles
    assert result_df[2, "bboxes"].to_list() == [] and result_df[3, "bboxes"].to_list() == []
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=50, tile_height=50), threshold_drop_ann=0.5)
    result_df, _ = _apply_tiling(df, None, plan, ["bboxes"])
    assert result_df[2, "bboxes"].to_list() == [[40.0, 10.0, 50.0, 30.0]]
    assert result_df[3, "bboxes"].to_list() == [[0.0, 10.0, 10.0, 30.0]]


def test_bbox_tiling_equal_box_counts_stay_list_columns():
    # Every tile holds the same number of boxes: polars must not turn the per-tile lists into fixed-size arrays.
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "bboxes": AttributeInfo(type=list, field=bbox_field(dtype=pl.Float32())),
        }
    )
    polars_schema = schema.attributes["image_info"].field.to_polars_schema("image_info")
    polars_schema.update(schema.attributes["bboxes"].field.to_polars_schema("bboxes"))
    df = pl.DataFrame(
        {"image_info": [{"width": 100, "height": 50}], "bboxes": [[[1, 1, 5, 5], [60, 10, 70, 20]]]},
        schema=polars_schema,
    )
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=50, tile_height=50), threshold_drop_ann=0.5)
    result_df, _ = _apply_tiling(df, None, plan, ["bboxes"])

    assert len(result_df) == 2
    assert result_df.schema["bboxes"] == df.schema["bboxes"]
    assert [len(b) for b in result_df["bboxes"]] == [1, 1]


def _polygon_tiling(polygons, threshold):
    schema = Schema(
        attributes={
            "image_info": AttributeInfo(type=dict, field=image_info_field()),
            "polygons": AttributeInfo(type=list, field=polygon_field(dtype=pl.Float32())),
        }
    )
    polars_schema = schema.attributes["image_info"].field.to_polars_schema("image_info")
    polars_schema.update(schema.attributes["polygons"].field.to_polars_schema("polygons"))
    df = pl.DataFrame({"image_info": [{"width": 100, "height": 50}], "polygons": [polygons]}, schema=polars_schema)
    plan = _create_tiling_plan(schema, TilingConfig(tile_width=50, tile_height=50), threshold_drop_ann=threshold)
    result_df, _ = _apply_tiling(df, None, plan, ["polygons"])
    return [[np.array(p.to_list()) for p in tile] for tile in result_df["polygons"]]


def test_polygon_tiling_clips_edge_polygons_and_keeps_inner_ones():
    inner = [[5, 5], [15, 5], [15, 15], [5, 15]]  # inside the left tile only
    straddling = [[40, 10], [60, 10], [60, 30], [40, 30]]  # cut in half by the tile edge at x=50
    left, right = _polygon_tiling([inner, straddling], threshold=0.5)

    assert len(left) == 2 and len(right) == 1

    def areas(tile):
        return sorted(
            round(abs(np.dot(p[:, 0], np.roll(p[:, 1], -1)) - np.dot(p[:, 1], np.roll(p[:, 0], -1))) / 2) for p in tile
        )

    assert areas(left) == [100, 200]
    assert areas(right) == [200]
    assert right[0][:, 0].min() == 0  # offset to the tile origin


def test_polygon_tiling_threshold_drops_mostly_cut_polygons():
    mostly_outside = [[45, 10], [75, 10], [75, 30], [45, 30]]  # 5 of 30 px visible in the left tile
    left, right = _polygon_tiling([mostly_outside], threshold=0.5)

    assert left == []
    assert len(right) == 1


def test_polygon_tiling_survives_self_intersecting_polygon():
    bowtie = [[10, 10], [40, 40], [40, 10], [10, 40]]  # GEOS rejects intersections with this ring
    valid = [[5, 5], [10, 5], [10, 10], [5, 10]]

    left, right = _polygon_tiling([bowtie, valid], threshold=0.5)

    assert len(left) >= 1  # the valid polygon is still tiled, no exception
    assert right == []


def test_polygon_tiling_repairs_self_intersecting_polygon_inside_one_tile():
    from shapely.geometry import Polygon as ShapelyPolygon

    bowtie = [[10, 10], [40, 40], [40, 10], [10, 40]]  # fully inside the left tile: no clipping needed

    left, _ = _polygon_tiling([bowtie], threshold=0.0)

    assert len(left) == 1
    assert ShapelyPolygon(np.asarray(left[0]).reshape(-1, 2)).is_valid  # repaired, not emitted as-is
