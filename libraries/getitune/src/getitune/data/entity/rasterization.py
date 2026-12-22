# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Polygon → mask rasterization, with matched cv2 and torch backends.

Backend selection follows the tensor's device, not a capability import: CPU
tensors take the cv2 path, accelerator tensors stay on-device via the torch
path. ``rasterize_crop`` exists specifically so Mask R-CNN target generation
can run on-device and drop its host round-trip.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import torch
from torchvision import tv_tensors

from getitune.data.entity.polygons import split_rings

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["rasterize", "rasterize_batch", "rasterize_crop"]

#: Pixel-centre convention. A pixel ``i`` is sampled at continuous coordinate
#: ``i + 0.5``. cv2 samples on the integer grid, so cv2 input is offset by
#: ``-_CENTRE_OFFSET``; the torch scanline adds it. Both backends MUST agree or
#: they disagree by one pixel along every boundary.
_CENTRE_OFFSET: float = 0.5

#: cv2 fixed-point fractional bits. ``fillPoly`` takes integer vertices;
#: rounding to whole pixels destroys small crops (a 28x28 mask target has no
#: sub-pixel budget to lose), so coordinates are passed in 1/16-pixel units.
_FILL_SHIFT: int = 4
_FILL_SCALE: int = 1 << _FILL_SHIFT

#: Upper bound on ``edges * pixels`` per torch scanline chunk. The even-odd
#: test is O(E x H x W) materialised; without chunking a large instance on a
#: large canvas allocates tens of GB.
_MAX_CHUNK_ELEMENTS: int = 2**24


def _rasterize_cv2(coords: torch.Tensor, height: int, width: int, dtype: torch.dtype) -> torch.Tensor:
    import cv2
    import numpy as np

    n = coords.shape[0]
    out = np.zeros((n, height, width), dtype=np.uint8)
    if n and height and width:
        lim = (2**30) / _FILL_SCALE  # keep the fixed-point values inside int32
        c = coords.detach().to("cpu", torch.float64).clamp_(-lim, lim)
        for i, inst in enumerate(c):
            rings = split_rings(inst)
            if not rings:
                continue
            pts = [np.round((r.numpy() - _CENTRE_OFFSET) * _FILL_SCALE).astype(np.int32) for r in rings]
            # Every ring of an instance in ONE fillPoly call: cv2 applies the
            # even-odd rule across the polygons passed in a single call, so
            # per-ring calls fill holes solid instead of cutting them out.
            cv2.fillPoly(out[i], pts, color=1, lineType=cv2.LINE_8, shift=_FILL_SHIFT)
    return torch.from_numpy(out).to(device=coords.device, dtype=dtype)


def _extract_ring_edges(coords: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Build per-vertex ring edges ``(p1, p2, active)`` for ``(N, P, 2)`` polygons on-device.

    Splits rings on NaN separator/padding rows and drops rings with fewer than 3
    vertices without any host synchronization (no ``.tolist()`` or Python loop).
    """
    n, p, _ = coords.shape
    device = coords.device
    finite = torch.isfinite(coords).all(dim=-1)  # (N, P)
    false_col = torch.zeros((n, 1), dtype=torch.bool, device=device)
    prev_finite = torch.cat([false_col, finite[:, :-1]], dim=1)
    next_finite = torch.cat([finite[:, 1:], false_col], dim=1)

    is_start = finite & ~prev_finite
    is_end = finite & ~next_finite
    idx = torch.arange(p, device=device, dtype=torch.long).unsqueeze(0).expand(n, p)

    ring_start = torch.cummax(torch.where(is_start, idx, -1), dim=1).values
    ring_end = torch.cummin(torch.where(is_end, idx, p).flip(1), dim=1).values.flip(1)
    active = finite & ((ring_end - ring_start + 1) >= 3)

    next_idx = torch.where(next_finite, (idx + 1).clamp(max=p - 1), ring_start.clamp(min=0))
    p2 = coords.gather(1, next_idx.unsqueeze(-1).expand(n, p, 2))
    zero_pt = torch.zeros_like(coords)
    p1 = torch.where(active.unsqueeze(-1), coords, zero_pt)
    p2 = torch.where(active.unsqueeze(-1), p2, zero_pt)
    return p1, p2, active


def _clip_segments_to_box(
    p1: torch.Tensor,
    p2: torch.Tensor,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Vectorized Liang-Barsky clip of ``(B, E, 2)`` segments to an axis-aligned box."""
    dx = p2[..., 0] - p1[..., 0]
    dy = p2[..., 1] - p1[..., 1]
    t0 = torch.zeros_like(dx)
    t1 = torch.ones_like(dx)
    visible = torch.ones_like(dx, dtype=torch.bool)

    for p_val, q_val in (
        (-dx, p1[..., 0] - xmin),
        (dx, xmax - p1[..., 0]),
        (-dy, p1[..., 1] - ymin),
        (dy, ymax - p1[..., 1]),
    ):
        parallel = p_val == 0
        visible = visible & ~(parallel & (q_val < 0))
        safe_p = torch.where(parallel, torch.ones_like(p_val), p_val)
        r = q_val / safe_p
        t0 = torch.where((p_val < 0) & ~parallel, torch.maximum(t0, r), t0)
        t1 = torch.where((p_val > 0) & ~parallel, torch.minimum(t1, r), t1)

    visible = visible & (t0 <= t1)
    delta = p2 - p1
    p1_c = p1 + t0.unsqueeze(-1) * delta
    p2_c = p1 + t1.unsqueeze(-1) * delta
    return p1_c, p2_c, visible


def _outline_masks(
    p1: torch.Tensor,
    p2: torch.Tensor,
    active: torch.Tensor,
    height: int,
    width: int,
) -> torch.Tensor:
    """Pixels ``cv2.fillPoly`` strokes along edges (LINE_8), fully on-device in float32.

    Clips segments to a small margin around the canvas and evaluates x-major
    edges over ``width`` columns and y-major edges over ``height`` rows so
    memory is strictly bounded by ``O(E_chunk * (H + W))`` regardless of
    out-of-bounds coordinates, with zero GPU-to-CPU syncs.
    """
    dev = p1.device
    b, num_edges, _ = p1.shape
    out_flat = torch.zeros((b, height * width), dtype=torch.int32, device=dev)
    if b == 0 or num_edges == 0:
        return out_flat.view(b, height, width).bool()

    p1_c, p2_c, visible = _clip_segments_to_box(p1, p2, -1.0, -1.0, float(width + 1), float(height + 1))
    act = active & visible

    # Same fixed-point -> integer pixel rounding cv2 applies before Line(), in float32.
    qa = torch.round((p1_c - _CENTRE_OFFSET) * _FILL_SCALE)
    va = torch.floor((qa + _FILL_SCALE / 2) / _FILL_SCALE)
    qb = torch.round((p2_c - _CENTRE_OFFSET) * _FILL_SCALE)
    vb = torch.floor((qb + _FILL_SCALE / 2) / _FILL_SCALE)

    xs = torch.arange(width, device=dev, dtype=torch.float32).view(1, 1, width)
    ys = torch.arange(height, device=dev, dtype=torch.float32).view(1, 1, height)
    xs_long = xs.long()
    ys_long = ys.long()

    per_edge = max(1, b * max(height, width))
    e_chunk = max(1, min(num_edges, _MAX_CHUNK_ELEMENTS // per_edge))

    for s in range(0, num_edges, e_chunk):
        sl = slice(s, s + e_chunk)
        va_c = va[:, sl]
        vb_c = vb[:, sl]
        act_c = act[:, sl]

        dx = vb_c[..., 0] - va_c[..., 0]
        dy = vb_c[..., 1] - va_c[..., 1]
        x_major = act_c & (dx.abs() >= dy.abs())
        y_major = act_c & (dy.abs() > dx.abs())

        # X-major edges: at most one pixel per column x in [0, width).
        x_lo = torch.minimum(va_c[..., 0], vb_c[..., 0]).unsqueeze(-1)
        x_hi = torch.maximum(va_c[..., 0], vb_c[..., 0]).unsqueeze(-1)
        in_x = x_major.unsqueeze(-1) & (xs >= x_lo) & (xs <= x_hi)
        dx_zero = (dx == 0).unsqueeze(-1)
        safe_dx = torch.where(dx == 0, torch.ones_like(dx), dx).unsqueeze(-1)
        tx = torch.where(dx_zero, torch.zeros_like(xs), (xs - va_c[..., 0].unsqueeze(-1)) / safe_dx)
        y_at = torch.round(va_c[..., 1].unsqueeze(-1) + tx * dy.unsqueeze(-1)).long()
        ok_x = in_x & (y_at >= 0) & (y_at < height)
        lin_x = (y_at.clamp(0, height - 1) * width + xs_long).reshape(b, -1)
        out_flat.scatter_add_(1, lin_x, ok_x.reshape(b, -1).to(torch.int32))

        # Y-major edges: at most one pixel per row y in [0, height).
        y_lo = torch.minimum(va_c[..., 1], vb_c[..., 1]).unsqueeze(-1)
        y_hi = torch.maximum(va_c[..., 1], vb_c[..., 1]).unsqueeze(-1)
        in_y = y_major.unsqueeze(-1) & (ys >= y_lo) & (ys <= y_hi)
        safe_dy = torch.where(dy == 0, torch.ones_like(dy), dy).unsqueeze(-1)
        ty = (ys - va_c[..., 1].unsqueeze(-1)) / safe_dy
        x_at = torch.round(va_c[..., 0].unsqueeze(-1) + ty * dx.unsqueeze(-1)).long()
        ok_y = in_y & (x_at >= 0) & (x_at < width)
        lin_y = (ys_long * width + x_at.clamp(0, width - 1)).reshape(b, -1)
        out_flat.scatter_add_(1, lin_y, ok_y.reshape(b, -1).to(torch.int32))

    return (out_flat > 0).view(b, height, width)


def _rasterize_torch(coords: torch.Tensor, height: int, width: int, dtype: torch.dtype) -> torch.Tensor:
    """Even-odd scanline fill, fully on-device, float32-safe, and chunked over instances/edges."""
    device = coords.device
    n = coords.shape[0]
    out = torch.zeros((n, height, width), dtype=torch.bool, device=device)
    if n == 0 or coords.shape[1] < 3 or height == 0 or width == 0:
        return out.to(dtype)

    coords_f = coords.to(torch.float32)
    p1, p2, active = _extract_ring_edges(coords_f)
    num_edges = p1.shape[1]

    ys = torch.arange(height, device=device, dtype=torch.float32) + _CENTRE_OFFSET
    xs = torch.arange(width, device=device, dtype=torch.float32) + _CENTRE_OFFSET
    px = xs.view(1, 1, 1, width)
    py = ys.view(1, 1, height, 1)

    pixels = max(1, height * width)
    n_chunk = max(1, min(n, _MAX_CHUNK_ELEMENTS // pixels))

    for n0 in range(0, n, n_chunk):
        n1 = min(n, n0 + n_chunk)
        bn = n1 - n0
        p1_b = p1[n0:n1]
        p2_b = p2[n0:n1]
        act_b = active[n0:n1]

        e_chunk = max(1, min(num_edges, _MAX_CHUNK_ELEMENTS // max(1, bn * pixels)))
        fill = torch.zeros((bn, height, width), dtype=torch.bool, device=device)

        for e0 in range(0, num_edges, e_chunk):
            e1 = min(num_edges, e0 + e_chunk)
            ex1 = p1_b[:, e0:e1, 0].unsqueeze(-1).unsqueeze(-1)
            ey1 = p1_b[:, e0:e1, 1].unsqueeze(-1).unsqueeze(-1)
            ex2 = p2_b[:, e0:e1, 0].unsqueeze(-1).unsqueeze(-1)
            ey2 = p2_b[:, e0:e1, 1].unsqueeze(-1).unsqueeze(-1)
            act_e = act_b[:, e0:e1].unsqueeze(-1).unsqueeze(-1)

            straddles = act_e & ((ey1 > py) != (ey2 > py))
            dy = ey2 - ey1
            denom = torch.where(dy == 0, torch.ones_like(dy), dy)
            x_at = (ex2 - ex1) * (py - ey1) / denom + ex1
            crossings = straddles & (px < x_at)
            # XOR-accumulate parity across all edges and rings of each instance:
            # even-odd parity makes multi-ring holes fall out automatically.
            fill ^= (crossings.sum(dim=1, dtype=torch.int32) & 1).bool()

        edge = _outline_masks(p1_b, p2_b, act_b, height, width)
        out[n0:n1] = fill | edge

    return out.to(dtype)


def rasterize(
    coords: torch.Tensor,
    canvas_size: tuple[int, int] | None = None,
    dtype: torch.dtype = torch.uint8,
) -> tv_tensors.Mask:
    """Rasterize NaN-padded polygons to an ``(N, H, W)`` mask.

    Args:
        coords: ``(N, P_max, 2)`` polygons, typically a ``KeyPoints``.
        canvas_size: ``(H, W)``. Defaults to ``coords.canvas_size`` when
            ``coords`` carries one.
        dtype: Output dtype.

    Returns:
        ``tv_tensors.Mask`` of shape ``(N, H, W)``.

    Raises:
        ValueError: If no canvas size is available or ``coords`` is not 3-D.
    """
    if canvas_size is None:
        canvas_size = getattr(coords, "canvas_size", None)
    if canvas_size is None:
        msg = "canvas_size must be given when coords carries no canvas_size"
        raise ValueError(msg)
    if coords.ndim != 3 or coords.shape[-1] != 2:
        msg = f"Expected polygons of shape (N, P, 2), got {tuple(coords.shape)}"
        raise ValueError(msg)

    height, width = int(canvas_size[0]), int(canvas_size[1])
    plain = torch.as_tensor(coords.data if hasattr(coords, "data") else coords)

    if plain.shape[0] == 0:
        return tv_tensors.Mask(torch.zeros((0, height, width), dtype=dtype, device=plain.device))

    if plain.device.type == "cpu":
        return tv_tensors.Mask(_rasterize_cv2(plain, height, width, dtype))
    return tv_tensors.Mask(_rasterize_torch(plain, height, width, dtype))


def rasterize_crop(
    coords: torch.Tensor,
    boxes: torch.Tensor,
    out_size: int | tuple[int, int],
    inds: torch.Tensor,
    dtype: torch.dtype = torch.float32,
) -> torch.Tensor:
    """Rasterize polygons directly into per-proposal crops.

    The polygon-native replacement for ``crop_and_resize_masks``: instead of
    rasterizing at full resolution and then ``roi_align``-ing down, each
    polygon is affinely mapped into its proposal's local frame and rasterized
    once at ``out_size``. This keeps everything on-device, which is what
    removes the host round-trip in Mask R-CNN target generation.

    Args:
        coords: ``(N, P_max, 2)`` polygons in image coordinates.
        boxes: ``(M, 4)`` proposals in XYXY image coordinates.
        out_size: Target crop size, ``int`` or ``(h, w)``.
        inds: ``(M,)`` index into ``coords`` giving each proposal's GT polygon.
        dtype: Output dtype.

    Returns:
        ``(M, out_h, out_w)`` tensor of crops.
    """
    out_h, out_w = (out_size, out_size) if isinstance(out_size, int) else out_size
    device = boxes.device
    m = boxes.shape[0]
    if m == 0 or coords.shape[0] == 0:
        return torch.zeros((m, out_h, out_w), dtype=dtype, device=device)

    plain = torch.as_tensor(coords.data if hasattr(coords, "data") else coords).to(device)
    sel = plain.index_select(0, inds.to(device=device, dtype=torch.long))

    x0 = boxes[:, 0].view(-1, 1)
    y0 = boxes[:, 1].view(-1, 1)
    # Degenerate proposals would divide by zero and poison the crop with inf.
    bw = (boxes[:, 2] - boxes[:, 0]).clamp(min=1e-4).view(-1, 1)
    bh = (boxes[:, 3] - boxes[:, 1]).clamp(min=1e-4).view(-1, 1)

    local = torch.empty_like(sel)
    local[..., 0] = (sel[..., 0] - x0) * (out_w / bw)
    local[..., 1] = (sel[..., 1] - y0) * (out_h / bh)

    if device.type == "cpu":
        return _rasterize_cv2(local, out_h, out_w, dtype)
    return _rasterize_torch(local, out_h, out_w, dtype)


def rasterize_batch(
    polygons: Sequence[torch.Tensor],
    canvas_size: tuple[int, int],
    dtype: torch.dtype = torch.uint8,
) -> list[tv_tensors.Mask]:
    """Rasterize one batch of per-sample polygons, each on its own canvas.

    Transitional bridge between the polygon-native data pipeline and the still
    mask-based model boundary. It runs *after* GPU augmentation, so polygons
    are already on-device and already at network resolution: this is the only
    rasterization left in the training path.

    Args:
        polygons: Per-sample ``(N_i, P_max, 2)`` NaN-padded polygons.
        canvas_size: Fallback ``(H, W)``, used only for polygons that carry no
            ``canvas_size`` of their own (e.g. plain tensors). ``KeyPoints``
            keep the canvas their coordinates actually live in, which with
            ``resize_targets=False`` is ``ori_shape``, not the network size.

        dtype: Mask dtype.

    Returns:
        One ``(N_i, H, W)`` mask per sample, in input order. Shapes may
        differ across samples when the polygons carry per-sample canvases.
    """
    return [rasterize(p, canvas_size=getattr(p, "canvas_size", None) or canvas_size, dtype=dtype) for p in polygons]
