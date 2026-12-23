# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Polygon → mask rasterization, with matched COCO-CPU and torch backends.

Both backends implement the COCO half-open pixel-centre fill convention
(matching ``pycocotools.mask.frPyObjects``) with even-odd parity across rings
so training targets and COCO RLE evaluation masks agree on identical polygons.

Backend selection follows the tensor's device, not a capability import: CPU
tensors take the ``pycocotools`` C path, accelerator tensors stay on-device
via the torch scanline path. ``rasterize_crop`` exists specifically so Mask
R-CNN target generation can run on-device and drop its host round-trip.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import pycocotools.mask as mask_utils
import torch
from torchvision import tv_tensors

from getitune.data.entity.polygons import split_rings

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = ["rasterize", "rasterize_batch", "rasterize_crop"]

#: Pixel-centre convention matching COCO's ``rleFrPoly``. Pixel ``i`` is
#: sampled at continuous coordinate ``i + 0.5`` with half-open ``(min, max]``
#: tie-breaking so an axis-aligned polygon ``[x0, x1] x [y0, y1]`` fills
#: ``(x1 - x0) * (y1 - y0)`` pixels on both CPU and accelerator backends.
_CENTRE_OFFSET: float = 0.5

#: Upper bound on elements per torch scanline chunk. Keeps transient ``int32``
#: difference buffers (``bn * H * (W + 1)``) and edge-row crossing tensors
#: (``bn * e_chunk * H``) around ~8 MiB per chunk.
_MAX_CHUNK_ELEMENTS: int = 2**21

#: Minimum canvas area (pixels) above which ``_rasterize_coco`` decodes each
#: instance on its tight integer bounding crop instead of the full canvas.
_TIGHT_BBOX_MIN_PIXELS: int = 64 * 64

#: Upper bound on quantized 1/5-pixel integer coordinates in ``_rasterize_torch``.
#: Keeps ``2 * dx * dy`` well below ``int64`` overflow even for degenerate crop
#: proposals while remaining exact up to 20,000,000 pixels.
_MAX_QUANTIZED_COORD: int = 10**8


def _clip_ring_to_rect(
    ring: np.ndarray,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
) -> np.ndarray:
    """Sutherland-Hodgman clip of a ``(P, 2)`` ring against an axis-aligned box."""
    pts = ring
    for axis, bound, keep_ge in (
        (0, xmin, True),
        (0, xmax, False),
        (1, ymin, True),
        (1, ymax, False),
    ):
        if len(pts) < 3:
            return pts[:0]
        vals = pts[:, axis]
        inside = vals >= bound if keep_ge else vals <= bound
        if inside.all():
            continue
        if not inside.any():
            return pts[:0]
        out: list[np.ndarray] = []
        n = len(pts)
        for i in range(n):
            a = pts[i]
            b = pts[(i + 1) % n]
            in_a = bool(inside[i])
            in_b = bool(inside[(i + 1) % n])
            if in_a and in_b:
                out.append(b)
            elif in_a and not in_b:
                t = (bound - a[axis]) / (b[axis] - a[axis])
                out.append(a + t * (b - a))
            elif not in_a and in_b:
                t = (bound - a[axis]) / (b[axis] - a[axis])
                out.append(a + t * (b - a))
                out.append(b)
        pts = np.asarray(out, dtype=np.float64)
    return pts


def _prepare_coco_ring(ring: np.ndarray, height: int, width: int) -> np.ndarray | None:
    """Return a flat float64 ring safe for ``pycocotools.mask.frPyObjects``, or ``None`` if empty.

    ``maskApi.c`` steps along polygon edges in 1/5-pixel integer units, so
    extreme out-of-bounds coordinates (e.g. degenerate RoI proposals scaled to
    ``1e6``) would allocate gigabytes or overflow ``int32``. Rings within a
    generous margin around the canvas pass through untouched for bit-exact
    ``pycocotools`` parity; only extreme out-of-bounds rings are clipped.
    """
    if len(ring) < 3:
        return None
    margin = max(64.0, float(max(height, width)))
    if (
        ring[:, 0].min() < -margin
        or ring[:, 0].max() > width + margin
        or ring[:, 1].min() < -margin
        or ring[:, 1].max() > height + margin
    ):
        ring = _clip_ring_to_rect(ring, -1.0, -1.0, float(width + 1), float(height + 1))
        if len(ring) < 3:
            return None
    return np.ascontiguousarray(ring, dtype=np.float64).reshape(-1)


def _rasterize_coco(coords: torch.Tensor, height: int, width: int, dtype: torch.dtype) -> torch.Tensor:
    """Rasterize on CPU via ``pycocotools.mask`` with even-odd parity across rings."""
    n = coords.shape[0]
    out = np.zeros((n, height, width), dtype=np.uint8)
    if n and height and width:
        use_tight_bbox = height * width > _TIGHT_BBOX_MIN_PIXELS
        c = coords.detach().to("cpu", torch.float64)
        for i, inst in enumerate(c):
            rings = split_rings(inst)
            if not rings:
                continue
            rings_np = [r.numpy() for r in rings]
            if use_tight_bbox:
                x0 = max(0, math.floor(min(float(r[:, 0].min()) for r in rings_np)))
                y0 = max(0, math.floor(min(float(r[:, 1].min()) for r in rings_np)))
                x1 = min(width, math.ceil(max(float(r[:, 0].max()) for r in rings_np)) + 1)
                y1 = min(height, math.ceil(max(float(r[:, 1].max()) for r in rings_np)) + 1)
                if x1 <= x0 or y1 <= y0:
                    continue
                crop_h, crop_w = y1 - y0, x1 - x0
                offset = np.array([x0, y0], dtype=np.float64) if (x0 or y0) else None
                prepared = [
                    flat
                    for r in rings_np
                    if (flat := _prepare_coco_ring(r - offset if offset is not None else r, crop_h, crop_w)) is not None
                ]
                if not prepared:
                    continue
                rles = mask_utils.frPyObjects(cast("Any", prepared), crop_h, crop_w)
                decoded = mask_utils.decode(rles)
                out[i, y0:y1, x0:x1] = (
                    decoded[:, :, 0] if decoded.shape[2] == 1 else np.bitwise_xor.reduce(decoded, axis=2)
                )
            else:
                prepared = [flat for r in rings_np if (flat := _prepare_coco_ring(r, height, width)) is not None]
                if not prepared:
                    continue
                rles = mask_utils.frPyObjects(cast("Any", prepared), height, width)
                decoded = mask_utils.decode(rles)
                # Even-odd parity across rings cuts out holes instead of unioning
                # them solid (pycocotools.merge() computes OR, not XOR).
                out[i] = decoded[:, :, 0] if decoded.shape[2] == 1 else np.bitwise_xor.reduce(decoded, axis=2)
    tensor = torch.from_numpy(out)
    if dtype == torch.bool and coords.device.type == "cpu":
        # out contains strictly {0, 1} uint8 values, so view(bool) is zero-copy.
        return tensor.view(torch.bool)
    return tensor.to(device=coords.device, dtype=dtype)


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


def _coco_column_crossings(
    p1_e: torch.Tensor,
    p2_e: torch.Tensor,
    act_e: torch.Tensor,
    uc: torch.Tensor,
    height: int,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Compute COCO 5x-quantized column crossings ``(straddles, yd)`` for one edge chunk.

    Mirrors ``rleFrPoly`` in COCO's ``common/maskApi.c`` in closed form without
    per-step edge walking: vertices are quantized onto the 1/5-pixel grid via
    ``trunc(5 * coord + 0.5)``, edges are normalized by dominant axis, and for
    every column ``c`` (grid position ``u_c = 5 * c + 2``) straddled by an
    active edge, ``yd`` is the exact ceiling row index in ``[0, height]`` where
    column parity toggles.
    """
    x1 = torch.trunc(p1_e[..., 0] * 5.0 + 0.5).clamp(-_MAX_QUANTIZED_COORD, _MAX_QUANTIZED_COORD).to(torch.int64)
    y1 = torch.trunc(p1_e[..., 1] * 5.0 + 0.5).clamp(-_MAX_QUANTIZED_COORD, _MAX_QUANTIZED_COORD).to(torch.int64)
    x2 = torch.trunc(p2_e[..., 0] * 5.0 + 0.5).clamp(-_MAX_QUANTIZED_COORD, _MAX_QUANTIZED_COORD).to(torch.int64)
    y2 = torch.trunc(p2_e[..., 1] * 5.0 + 0.5).clamp(-_MAX_QUANTIZED_COORD, _MAX_QUANTIZED_COORD).to(torch.int64)

    dx_abs = (x2 - x1).abs()
    dy_abs = (y2 - y1).abs()
    shallow = dx_abs >= dy_abs
    flip = (shallow & (x1 > x2)) | (~shallow & (y1 > y2))

    xs = torch.where(flip, x2, x1).unsqueeze(-1)
    xe = torch.where(flip, x1, x2).unsqueeze(-1)
    ys = torch.where(flip, y2, y1).unsqueeze(-1)
    ye = torch.where(flip, y1, y2).unsqueeze(-1)

    dx = (xe - xs).abs()
    dy = (ye - ys).abs()
    straddles = act_e.unsqueeze(-1) & ((xs > uc) != (xe > uc))

    safe_2dx = torch.where(dx > 0, 2 * dx, torch.ones_like(dx))
    t0 = torch.where(straddles, uc - xs, torch.zeros_like(uc))
    num0 = 2 * (ys * dx + (ye - ys) * t0) + dx
    num1 = 2 * (ys * dx + (ye - ys) * (t0 + 1)) + dx
    vmin_shallow = torch.minimum(
        torch.div(num0, safe_2dx, rounding_mode="trunc"),
        torch.div(num1, safe_2dx, rounding_mode="trunc"),
    )

    u_inc = torch.where(straddles, uc - xs, torch.zeros_like(uc))
    u_dec = torch.where(straddles, xs - uc, torch.zeros_like(uc))
    t_inc = torch.div((2 * u_inc + 1) * dy + safe_2dx - 1, safe_2dx, rounding_mode="floor")
    t_dec = torch.div((2 * u_dec - 1) * dy, safe_2dx, rounding_mode="floor") + 1
    vmin_steep = ys + torch.where(xe > xs, t_inc, t_dec) - 1

    vmin = torch.where(shallow.unsqueeze(-1), vmin_shallow, vmin_steep)
    yd = torch.div(vmin + 2, 5, rounding_mode="floor").clamp(0, height)
    return straddles, yd


def _fill_chunk_diff(
    p1_b: torch.Tensor,
    p2_b: torch.Tensor,
    act_b: torch.Tensor,
    uc: torch.Tensor,
    height: int,
    width: int,
) -> torch.Tensor:
    """Fast O(bn * E * W + bn * H * W) column-scan fill via 1-D difference buffer."""
    bn, num_edges, _ = p1_b.shape
    device = p1_b.device
    e_chunk = max(1, min(num_edges, _MAX_CHUNK_ELEMENTS // max(1, bn * width)))
    diff = torch.zeros((bn, width, height + 1), dtype=torch.int32, device=device)

    for e0 in range(0, num_edges, e_chunk):
        e1 = min(num_edges, e0 + e_chunk)
        straddles, yd = _coco_column_crossings(p1_b[:, e0:e1], p2_b[:, e0:e1], act_b[:, e0:e1], uc, height)
        diff.scatter_add_(2, yd.transpose(1, 2), straddles.transpose(1, 2).to(torch.int32))

    # Prefix count up to y is #{crossings with yd <= y}; parity matches COCO's RLE scan.
    diff.cumsum_(dim=2)
    interior = diff[..., :height]
    interior.bitwise_and_(1)
    return interior.transpose(1, 2)


def _fill_chunk_deterministic(
    p1_b: torch.Tensor,
    p2_b: torch.Tensor,
    act_b: torch.Tensor,
    uc: torch.Tensor,
    height: int,
    width: int,
) -> torch.Tensor:
    """Deterministic O(bn * W * (E log E + H log E)) column-scan fallback.

    Avoids ``scatter_add_`` (flagged non-deterministic on CUDA/XPU) without
    broadcasting edges across all ``H * W`` pixels: sorts per-column crossing
    rows and counts ``yd <= y`` via ``torch.searchsorted``.
    """
    bn, num_edges, _ = p1_b.shape
    device = p1_b.device
    e_chunk = max(1, min(num_edges, _MAX_CHUNK_ELEMENTS // max(1, bn * width)))
    fill = torch.zeros((bn, width, height), dtype=torch.bool, device=device)
    ys = (
        torch.arange(height, device=device, dtype=torch.int32).view(1, 1, height).expand(bn, width, height).contiguous()
    )
    sentinel = torch.tensor(height + 1, device=device, dtype=torch.int32)

    for e0 in range(0, num_edges, e_chunk):
        e1 = min(num_edges, e0 + e_chunk)
        straddles, yd = _coco_column_crossings(p1_b[:, e0:e1], p2_b[:, e0:e1], act_b[:, e0:e1], uc, height)
        yd_col = torch.where(straddles, yd.to(torch.int32), sentinel).transpose(1, 2).contiguous()
        sorted_yd = yd_col.sort(dim=-1).values
        counts = torch.searchsorted(sorted_yd, ys, right=True)
        fill ^= (counts & 1).bool()

    return fill.transpose(1, 2)


def _rasterize_torch(coords: torch.Tensor, height: int, width: int, dtype: torch.dtype) -> torch.Tensor:
    """Even-odd column-scan fill matching COCO's 5x edge discretization, on-device and chunked.

    Uses a 1-D difference buffer (``O(N * E * W + N * H * W)``) by default and
    switches to a ``sort`` + ``searchsorted`` column scan on CUDA/XPU when
    ``torch.use_deterministic_algorithms(True)`` is enabled (PyTorch flags
    ``scatter_add_`` as non-deterministic on CUDA even for integer inputs).
    """
    device = coords.device
    n = coords.shape[0]
    if n == 0 or coords.shape[1] < 3 or height == 0 or width == 0:
        return torch.zeros((n, height, width), dtype=dtype, device=device)

    out = torch.empty((n, height, width), dtype=dtype, device=device)
    coords_f = coords.to(torch.float32)
    p1, p2, active = _extract_ring_edges(coords_f)

    use_deterministic_fallback = device.type in {"cuda", "xpu"} and torch.are_deterministic_algorithms_enabled()
    uc = (torch.arange(width, device=device, dtype=torch.int64) * 5 + 2).view(1, 1, width)
    col_elems = max(1, width * (height + 1))
    n_chunk = max(1, min(n, _MAX_CHUNK_ELEMENTS // col_elems))
    filler = _fill_chunk_deterministic if use_deterministic_fallback else _fill_chunk_diff

    for n0 in range(0, n, n_chunk):
        n1 = min(n, n0 + n_chunk)
        out[n0:n1] = filler(p1[n0:n1], p2[n0:n1], active[n0:n1], uc, height, width)

    return out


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
        return tv_tensors.Mask(_rasterize_coco(plain, height, width, dtype))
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

    crops = (
        _rasterize_coco(local, out_h, out_w, dtype)
        if device.type == "cpu"
        else _rasterize_torch(local, out_h, out_w, dtype)
    )

    # When coords carries its own source canvas (e.g. KeyPoints after a native
    # crop + stack_batch padding), proposals may extend beyond that canvas into
    # padded image regions where dense masks are zero. Mask crop pixels whose
    # image-space centres lie outside [0, canvas_w) x [0, canvas_h) without
    # altering the proposal-to-crop coordinate mapping.
    canvas = getattr(coords, "canvas_size", None)
    if canvas is not None:
        canvas_h, canvas_w = float(canvas[0]), float(canvas[1])
        cx = (torch.arange(out_w, device=device, dtype=torch.float32) + _CENTRE_OFFSET).view(1, out_w)
        cy = (torch.arange(out_h, device=device, dtype=torch.float32) + _CENTRE_OFFSET).view(1, out_h)
        img_x = x0 + cx * (bw / out_w)
        img_y = y0 + cy * (bh / out_h)
        in_canvas = ((img_x >= 0.0) & (img_x < canvas_w)).unsqueeze(1) & (
            (img_y >= 0.0) & (img_y < canvas_h)
        ).unsqueeze(2)
        crops.masked_fill_(~in_canvas, 0)

    return crops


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
