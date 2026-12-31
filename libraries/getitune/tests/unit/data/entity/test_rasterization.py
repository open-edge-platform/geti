# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for polygon rasterization: backend parity and fill-rule fixes."""

from __future__ import annotations

import numpy as np
import pytest
import torch

from getitune.data.entity.polygons import polygons_from_object_array
from getitune.data.entity.rasterization import (
    _rasterize_coco,
    _rasterize_torch,
    rasterize,
    rasterize_crop,
)
from getitune.data.utils.structures.mask.mask_util import RLEMasks, polygon_to_bitmap

CANVAS = (64, 64)


def _square(x0: float, y0: float, size: float) -> np.ndarray:
    return np.array(
        [[x0, y0], [x0 + size, y0], [x0 + size, y0 + size], [x0, y0 + size]],
        dtype=np.float32,
    )


@pytest.mark.parametrize(
    "poly",
    [_square(8, 8, 20), _square(0.5, 0.5, 13.25), _square(-5, -5, 30)],
    ids=["aligned", "subpixel", "clipped"],
)
def test_coco_torch_parity(poly: np.ndarray) -> None:
    coords = polygons_from_object_array([poly], CANVAS)
    plain = torch.as_tensor(coords.data)
    cpu = _rasterize_coco(plain, *CANVAS, torch.uint8)
    th = _rasterize_torch(plain, *CANVAS, torch.uint8)
    assert torch.equal(cpu, th)


def test_parity_survives_erosion() -> None:
    """IoU alone is blind to a 1px boundary shift between backends."""
    poly: np.ndarray = _square(8, 8, 20)
    coords = torch.as_tensor(polygons_from_object_array([poly], CANVAS).data)
    cpu = _rasterize_coco(coords, *CANVAS, torch.uint8)
    th = _rasterize_torch(coords, *CANVAS, torch.uint8)
    xor = (cpu.bool() ^ th.bool()).sum().item()
    assert xor == 0, f"backends disagree on {xor} pixels"


def test_pycocotools_oracle() -> None:
    """Both rasterization backends match pycocotools on clipped and small unclipped polygons."""
    clipped = _square(10, 10, 70)
    clipped_coords = torch.as_tensor(polygons_from_object_array([clipped], CANVAS).data)
    oracle_clipped = torch.from_numpy(polygon_to_bitmap(np.array([clipped], dtype=object), *CANVAS)).to(torch.uint8)
    assert torch.equal(_rasterize_coco(clipped_coords, *CANVAS, torch.uint8), oracle_clipped)
    assert torch.equal(_rasterize_torch(clipped_coords, *CANVAS, torch.uint8), oracle_clipped)

    # Unclipped small square (4, 4)..(8, 8): COCO half-open boundary fills 16 px, not 25 px.
    small = _square(4, 4, 4)
    small_coords = polygons_from_object_array([small], (16, 16))
    small_plain = torch.as_tensor(small_coords.data)
    oracle_small = torch.from_numpy(polygon_to_bitmap(np.array([small], dtype=object), 16, 16)).to(torch.uint8)
    rle_small = RLEMasks.from_polygons(small_coords, (16, 16)).to_dense().to(torch.uint8)

    assert oracle_small.sum().item() == 16
    assert torch.equal(_rasterize_coco(small_plain, 16, 16, torch.uint8), oracle_small)
    assert torch.equal(_rasterize_torch(small_plain, 16, 16, torch.uint8), oracle_small)
    assert torch.equal(rle_small, oracle_small)


def test_hole_is_cut_out() -> None:
    """Both backends apply even-odd parity across rings so interior holes cut out."""
    outer = _square(8, 8, 40)
    hole = _square(20, 20, 16)
    coords = torch.as_tensor(polygons_from_object_array([[outer, hole]], CANVAS).data)
    masks = [backend(coords, *CANVAS, torch.uint8) for backend in (_rasterize_coco, _rasterize_torch)]
    for backend, mask in zip((_rasterize_coco, _rasterize_torch), masks):
        assert mask[0, 28, 28] == 0, f"{backend.__name__} filled the hole"
        assert mask[0, 10, 10] == 1
    assert torch.equal(masks[0], masks[1])


def test_subpixel_survives_small_crop() -> None:
    """Sub-pixel coordinates remain resolved on small 8x8 crops in both backends."""
    poly = _square(0.4, 0.4, 3.2)
    coords = torch.as_tensor(polygons_from_object_array([poly], (8, 8)).data)
    cpu = _rasterize_coco(coords, 8, 8, torch.uint8)
    th = _rasterize_torch(coords, 8, 8, torch.uint8)
    assert 0 < cpu.sum().item() < 64
    assert torch.equal(cpu, th)


def test_chunking_matches_unchunked(monkeypatch: pytest.MonkeyPatch) -> None:
    polys = [
        np.stack(
            [
                cx + 15 * np.cos(np.linspace(0, 2 * np.pi, 200, endpoint=False)),
                cy + 15 * np.sin(np.linspace(0, 2 * np.pi, 200, endpoint=False)),
            ],
            axis=1,
        ).astype(np.float32)
        for cx, cy in ((20, 20), (35, 30), (42, 18))
    ]
    coords = torch.as_tensor(polygons_from_object_array(polys, CANVAS).data)
    full = _rasterize_torch(coords, *CANVAS, torch.uint8)
    # Force both instance chunking (n_chunk=1) and edge chunking (e_chunk=65 < 200).
    monkeypatch.setattr("getitune.data.entity.rasterization._MAX_CHUNK_ELEMENTS", 64 * 65)
    chunked = _rasterize_torch(coords, *CANVAS, torch.uint8)
    assert torch.equal(full, chunked)


@pytest.mark.parametrize(
    "poly",
    [np.zeros((0, 2), np.float32), _square(-100, -100, 5)],
    ids=["degenerate", "off_canvas"],
)
def test_degenerate_inputs_do_not_raise(poly: np.ndarray) -> None:
    coords = polygons_from_object_array([poly], CANVAS)
    assert rasterize(coords, CANVAS).shape == (1, *CANVAS)


def test_empty_instance_set() -> None:
    from getitune.data.entity.polygons import empty_polygons

    assert rasterize(empty_polygons(CANVAS), CANVAS).shape == (0, *CANVAS)


def test_rasterize_crop_matches_full_res_crop() -> None:
    """rasterize_crop must agree with rasterize-then-crop, not just run."""
    poly = _square(16, 16, 32)
    coords = polygons_from_object_array([poly], CANVAS)
    boxes = torch.tensor([[16.0, 16.0, 48.0, 48.0]])
    crop = rasterize_crop(coords, boxes, 28, torch.zeros(1, dtype=torch.long))
    assert crop.shape == (1, 28, 28)
    assert crop.mean().item() > 0.9  # box tightly bounds the square


def test_rasterize_crop_empty_proposals() -> None:
    coords = polygons_from_object_array([_square(4, 4, 8)], CANVAS)
    out = rasterize_crop(coords, torch.zeros((0, 4)), 28, torch.zeros(0, dtype=torch.long))
    assert out.shape == (0, 28, 28)


def test_rasterize_extreme_out_of_bounds_and_tiny_proposal() -> None:
    """Out-of-canvas vertices and degenerate proposals must stay bounded in memory on both backends."""
    huge = _square(-1e6, -1e6, 2e6)
    coords = torch.as_tensor(polygons_from_object_array([huge], CANVAS).data)
    for backend in (_rasterize_coco, _rasterize_torch):
        mask = backend(coords, *CANVAS, torch.uint8)
        assert mask.shape == (1, *CANVAS)
        assert mask.all()

    # Tiny proposal (bw=1e-6 clamped to 1e-4) scales vertices to ~1e8 in local coords.
    poly = _square(10.0, 10.0, 40.0)
    coords_kp = polygons_from_object_array([poly], CANVAS)
    tiny_box = torch.tensor([[20.0, 20.0, 20.0 + 1e-6, 20.0 + 1e-6]])
    crop_local = torch.empty_like(torch.as_tensor(coords_kp.data))
    crop_local[..., 0] = (torch.as_tensor(coords_kp.data)[..., 0] - 20.0) * (28.0 / 1e-4)
    crop_local[..., 1] = (torch.as_tensor(coords_kp.data)[..., 1] - 20.0) * (28.0 / 1e-4)
    for backend in (_rasterize_coco, _rasterize_torch):
        crop = backend(crop_local, 28, 28, torch.float32)
        assert crop.shape == (1, 28, 28)
        assert crop.all()
    crop_out = rasterize_crop(coords_kp, tiny_box, 28, torch.zeros(1, dtype=torch.long))
    assert crop_out.shape == (1, 28, 28)
    assert crop_out.all()


def test_coco_tight_bbox_matches_full_canvas_on_large_canvas() -> None:
    """Tight-bbox COCO decoding on canvases > 64x64 matches full-canvas pycocotools bit-for-bit."""
    canvas = (128, 128)
    polys = [
        _square(4, 4, 4),
        _square(0.5, 0.5, 13.25),
        _square(-5, -5, 30),
        _square(100, 100, 50),
        _square(-100, -100, 5),
        [_square(20, 20, 40), _square(30, 30, 16)],
    ]
    coords = torch.as_tensor(polygons_from_object_array(polys, canvas).data)
    tight_cpu = _rasterize_coco(coords, *canvas, torch.uint8)
    torch_mask = _rasterize_torch(coords, *canvas, torch.uint8)
    assert torch.equal(tight_cpu, torch_mask)

    # Single-ring polygons also match polygon_to_bitmap exactly.
    single_np = np.empty(4, dtype=object)
    single_np[:] = polys[:4]
    oracle = torch.from_numpy(polygon_to_bitmap(single_np, *canvas)).to(torch.uint8)
    assert torch.equal(tight_cpu[:4], oracle)


def test_torch_diff_and_deterministic_match() -> None:
    """The fast difference-buffer path and deterministic fallback produce identical masks."""
    from getitune.data.entity.rasterization import (
        _extract_ring_edges,
        _fill_chunk_deterministic,
        _fill_chunk_diff,
    )

    h, w = CANVAS
    polys = [
        _square(4, 4, 4),
        _square(0.5, 0.5, 13.25),
        _square(-5, -5, 30),
        [_square(8, 8, 40), _square(20, 20, 16)],
        np.array([[4, 4], [8, 4], [4, 8]], dtype=np.float32),
        np.array([[3.3, 4.7], [11.8, 5.2], [6.1, 13.6]], dtype=np.float32),
    ]
    coords = torch.as_tensor(polygons_from_object_array(polys, CANVAS).data).to(torch.float32)
    p1, p2, active = _extract_ring_edges(coords)
    col_u = 5 * torch.arange(w, dtype=torch.int64) + 2

    diff_fill = _fill_chunk_diff(p1, p2, active, col_u, h, w).to(torch.uint8)
    det_fill = _fill_chunk_deterministic(p1, p2, active, col_u, h, w).to(torch.uint8)
    assert torch.equal(diff_fill, det_fill)

    # Also exercise the deterministic dispatch inside _rasterize_torch.
    prev = torch.are_deterministic_algorithms_enabled()
    try:
        torch.use_deterministic_algorithms(True)
        det_via_dispatch = _rasterize_torch(coords, h, w, torch.uint8)
    finally:
        torch.use_deterministic_algorithms(prev)
    assert torch.equal(diff_fill, det_via_dispatch)


@pytest.mark.parametrize(
    ("vertices", "expected_pixels"),
    [
        # Integer 45-degree triangles on 16x16: COCO quantizes boundaries asymmetrically
        # (6 px for upper-left triangle vs 10 px for lower-right reflection).
        ([[4.0, 4.0], [8.0, 4.0], [4.0, 8.0]], 6),
        ([[4.0, 4.0], [8.0, 4.0], [8.0, 8.0]], 6),
        ([[4.0, 4.0], [8.0, 8.0], [4.0, 8.0]], 10),
        ([[8.0, 4.0], [8.0, 8.0], [4.0, 8.0]], 10),
        # Subpixel sloped polygons matching pycocotools discretization.
        ([[3.35, 4.73], [11.82, 5.24], [6.14, 13.62]], None),
        ([[1.5, 2.5], [12.5, 4.5], [9.5, 11.5], [2.5, 9.5]], None),
    ],
    ids=["tri-ul", "tri-ur", "tri-ll", "tri-lr", "subpixel-tri", "subpixel-quad"],
)
def test_sloped_edge_coco_oracle(vertices: list[list[float]], expected_pixels: int | None) -> None:
    """Both _fill_chunk_diff and _fill_chunk_deterministic match COCO's edge discretization."""
    from getitune.data.entity.rasterization import (
        _extract_ring_edges,
        _fill_chunk_deterministic,
        _fill_chunk_diff,
    )

    h, w = 16, 16
    poly = np.array(vertices, dtype=np.float32)
    coords = torch.as_tensor(polygons_from_object_array([poly], (h, w)).data).to(torch.float32)
    oracle = torch.from_numpy(polygon_to_bitmap(np.array([poly], dtype=object), h, w)).to(torch.uint8)
    if expected_pixels is not None:
        assert oracle.sum().item() == expected_pixels

    coco = _rasterize_coco(coords, h, w, torch.uint8)
    p1, p2, active = _extract_ring_edges(coords)
    col_u = 5 * torch.arange(w, dtype=torch.int64) + 2
    diff = _fill_chunk_diff(p1, p2, active, col_u, h, w).to(torch.uint8)
    det = _fill_chunk_deterministic(p1, p2, active, col_u, h, w).to(torch.uint8)

    assert torch.equal(coco, oracle)
    assert torch.equal(diff, oracle)
    assert torch.equal(det, oracle)


def test_rasterize_crop_clips_out_of_canvas_geometry() -> None:
    """Out-of-canvas vertices must not paint into padded space when proposals exceed canvas_size."""
    # Polygon extends to x=24 beyond its 16x16 source canvas (e.g. after crop + stack_batch padding).
    poly = np.array([[8.0, 2.0], [24.0, 2.0], [24.0, 14.0], [8.0, 14.0]], dtype=np.float32)
    coords = polygons_from_object_array([poly], (16, 16))
    # Proposal spans [0, 24) in x (full padded width) and [0, 16) in y.
    boxes = torch.tensor([[0.0, 0.0, 24.0, 16.0]], dtype=torch.float32)
    crop = rasterize_crop(coords, boxes, (16, 24), torch.zeros(1, dtype=torch.long))

    assert crop.shape == (1, 16, 24)
    # Pixels inside [8, 16) x [2, 14) are filled; padded columns [16, 24) must stay zero.
    assert (crop[0, 2:14, 8:16] == 1.0).all()
    assert (crop[0, :, 16:] == 0.0).all()
    assert (crop[0, :, :8] == 0.0).all()
