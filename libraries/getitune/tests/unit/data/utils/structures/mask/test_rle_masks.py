# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import numpy as np
import pycocotools.mask as mask_utils
import pytest
import torch

from getitune.data.utils.structures.mask.mask_util import RLEMasks, crop_to_rle, encode_rle, polygon_to_bitmap


@pytest.mark.parametrize("fill", [0.0, 0.1, 0.5, 1.0])
def test_crop_to_rle_equals_encoding_the_pasted_canvas(fill):
    rng = np.random.default_rng(0)
    height, width = 41, 67
    for _ in range(200):
        h, w = rng.integers(1, 20), rng.integers(1, 30)
        x, y = rng.integers(0, width - w + 1), rng.integers(0, height - h + 1)
        mask = rng.random((h, w)) < fill
        canvas = np.zeros((height, width), dtype=bool)
        canvas[y : y + h, x : x + w] = mask

        rle = crop_to_rle(mask, x, y, (height, width))  # pyrefly: ignore[bad-argument-type]

        assert rle == encode_rle(torch.from_numpy(canvas))
        assert (
            mask_utils.decode(
                mask_utils.frPyObjects(rle, height, width)  # pyrefly: ignore[no-matching-overload]
            ).astype(  # pyrefly: ignore[no-matching-overload]
                bool
            )  # pyrefly: ignore[no-matching-overload]
            == canvas  # pyrefly: ignore[no-matching-overload]
        ).all()  # pyrefly: ignore[no-matching-overload]


def test_rle_masks_from_polygons_matches_dense_rasterization_and_selects_instances():
    polygons = np.empty(3, dtype=object)
    polygons[:] = [
        np.array([[2, 2], [10, 2], [10, 8], [2, 8]], dtype=np.float32),
        np.array([[20, 5], [30, 5], [25, 15]], dtype=np.float32),
        np.array([[1, 20], [15, 20], [15, 28], [1, 28]], dtype=np.float32),
    ]

    rles = RLEMasks.from_polygons(polygons, (32, 40))

    assert len(rles) == 3
    assert (rles.to_dense().numpy() == polygon_to_bitmap(polygons, 32, 40)).all()
    assert len(rles[[0, 2]]) == 2
    assert len(rles[torch.tensor([True, False, True])]) == 2
    assert len(RLEMasks.from_polygons(None, (32, 40))) == 0
    assert RLEMasks.from_polygons(None, (32, 40)).to_dense().shape == (0, 32, 40)


def test_rle_masks_refuses_to_decode_when_dense_would_be_too_large():
    rles = RLEMasks.from_polygons(
        np.array([np.array([[0, 0], [5, 0], [5, 5]], dtype=np.float32)], dtype=object), (100, 100)
    )

    with pytest.raises(MemoryError):
        rles.to_dense(max_bytes=1000)


def test_rle_masks_scalar_index_selects_one_instance():
    polygons = np.empty(2, dtype=object)
    polygons[:] = [
        np.array([[2, 2], [10, 2], [10, 8], [2, 8]], dtype=np.float32),
        np.array([[20, 5], [30, 5], [25, 15]], dtype=np.float32),
    ]
    rles = RLEMasks.from_polygons(polygons, (32, 40))

    assert len(rles[1]) == 1
    assert rles[1].rles == [rles.rles[1]]
    assert len(rles[torch.tensor(0)]) == 1


def test_rle_masks_from_polygon_tensor_preserves_hole_parity():
    """Multi-ring polygon tensor with outer ring + hole uses even-odd fill matching ``rasterize``."""
    from getitune.data.entity.polygons import pad_polygons
    from getitune.data.entity.rasterization import rasterize
    from getitune.data.utils.structures.mask.mask_util import gt_instances_to_rle

    outer = torch.tensor([[4.0, 4.0], [28.0, 4.0], [28.0, 28.0], [4.0, 28.0]], dtype=torch.float32)
    hole = torch.tensor([[10.0, 10.0], [22.0, 10.0], [22.0, 22.0], [10.0, 22.0]], dtype=torch.float32)
    sep = torch.full((1, 2), float("nan"), dtype=torch.float32)
    single = torch.tensor([[2.0, 2.0], [8.0, 2.0], [8.0, 8.0], [2.0, 8.0]], dtype=torch.float32)
    polys = pad_polygons([torch.cat([outer, sep, hole], dim=0), single], canvas_size=(32, 32))

    rles = RLEMasks.from_polygons(polys, (32, 32))
    decoded = rles.to_dense()
    expected = rasterize(polys, canvas_size=(32, 32), dtype=torch.bool)

    assert len(rles) == 2
    assert torch.equal(decoded, expected)
    assert bool(decoded[0, 6, 6]) is True
    assert bool(decoded[0, 16, 16]) is False  # hole must stay empty, not filled by union

    gt_rles = gt_instances_to_rle(None, polys)
    assert len(gt_rles) == 2
    gt_decoded = RLEMasks(gt_rles, (32, 32)).to_dense()
    assert torch.equal(gt_decoded, expected)
    assert bool(gt_decoded[0, 16, 16]) is False


def test_small_unclipped_polygon_exact_parity_across_rasterizers_and_rle():
    """An unclipped (4, 4)..(8, 8) square produces the exact 16-pixel COCO mask everywhere."""
    from getitune.data.entity.polygons import pad_polygons
    from getitune.data.entity.rasterization import _rasterize_coco, _rasterize_torch, rasterize
    from getitune.data.utils.structures.mask.mask_util import gt_instances_to_rle

    square = torch.tensor([[4.0, 4.0], [8.0, 4.0], [8.0, 8.0], [4.0, 8.0]], dtype=torch.float32)
    polys = pad_polygons([square], canvas_size=(16, 16))
    plain = torch.as_tensor(polys.data)

    expected = torch.zeros((1, 16, 16), dtype=torch.bool)
    expected[0, 4:8, 4:8] = True

    rle_tensor = RLEMasks.from_polygons(polys, (16, 16)).to_dense()
    gt_rle = RLEMasks(gt_instances_to_rle(None, polys), (16, 16)).to_dense()
    rast_cpu = rasterize(polys, canvas_size=(16, 16), dtype=torch.bool).data
    rast_coco = _rasterize_coco(plain, 16, 16, torch.bool)
    rast_torch = _rasterize_torch(plain, 16, 16, torch.bool)
    oracle = torch.from_numpy(polygon_to_bitmap(np.array([square.numpy()], dtype=object), 16, 16))

    for mask in (rle_tensor, gt_rle, rast_cpu, rast_coco, rast_torch, oracle):
        assert mask.sum().item() == 16
        assert torch.equal(mask, expected)
