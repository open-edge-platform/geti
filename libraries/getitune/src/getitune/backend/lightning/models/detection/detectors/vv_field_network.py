"""VV Field Wide detection network."""

from __future__ import annotations

import hashlib
import json
from io import BytesIO
from typing import TYPE_CHECKING
from zipfile import ZipFile

import numpy as np
import torch
from torch import nn
from torch.nn import functional
from torchvision.models import resnet50

if TYPE_CHECKING:
    from pathlib import Path


def _conv(in_channels: int, out_channels: int, kernel_size: int = 3, stride: int = 1) -> nn.Sequential:
    return nn.Sequential(
        nn.Conv2d(in_channels, out_channels, kernel_size, stride, kernel_size // 2, bias=False),
        nn.BatchNorm2d(out_channels),
        nn.SiLU(),
    )


class FieldHead(nn.Module):
    """Classification and localization heads for one feature level."""

    def __init__(self, width: int, classes: int) -> None:
        super().__init__()
        self.detect = nn.Sequential(_conv(width, width), nn.Conv2d(width, classes, 1))
        self.geom = nn.Sequential(_conv(width, width), nn.Conv2d(width, 5, 1))
        nn.init.constant_(self.detect[-1].bias, -4.6)
        nn.init.normal_(self.detect[-1].weight, std=0.01)
        nn.init.zeros_(self.geom[-1].bias)
        nn.init.normal_(self.geom[-1].weight, std=0.01)

    def forward(self, features: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Predict class logits and box geometry."""
        return self.detect(features), self.geom(features)


class FieldWide(nn.Module):
    """Four-level VV Field network compatible with the public release."""

    steps = (4, 8, 16, 32)
    bands = ((0, 42), (32, 100), (80, 224), (176, float("inf")))

    def __init__(self, classes: int) -> None:
        super().__init__()
        backbone = resnet50(weights=None)
        self.stem = nn.Sequential(backbone.conv1, backbone.bn1, backbone.relu, backbone.maxpool, backbone.layer1)
        self.mid = backbone.layer2
        self.deep = backbone.layer3
        self.reduce4 = _conv(256, 40, 1)
        self.reduce8 = _conv(512, 80, 1)
        self.reduce16 = _conv(1024, 128, 1)
        self.context = nn.Sequential(_conv(128, 96, stride=2), _conv(96, 96))
        self.join16 = nn.Sequential(_conv(224, 112, 1), _conv(112, 96))
        self.join8 = nn.Sequential(_conv(176, 96, 1), _conv(96, 80))
        self.detail = _conv(48, 16, 1)
        self.join4 = nn.Sequential(_conv(136, 64, 1), _conv(64, 48))
        self.feedback8 = _conv(48, 32, stride=2)
        self.refine8 = _conv(112, 80, 1)
        self.feedback16 = _conv(80, 48, stride=2)
        self.refine16 = _conv(144, 96, 1)
        self.heads = nn.ModuleList(FieldHead(width, classes) for width in (48, 80, 96, 96))
        self.expand32 = nn.Sequential(nn.Conv2d(96, 96, 3, padding=3, dilation=3, bias=False), nn.BatchNorm2d(96))
        nn.init.zeros_(self.expand32[1].weight)
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1) * 255)
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1) * 255)

    def forward(self, images: torch.Tensor) -> list[tuple[torch.Tensor, torch.Tensor]]:
        """Predict dense scores and geometry at four resolutions."""
        images = (images.float() - self.mean) / self.std
        low = functional.avg_pool2d(images, 2)
        detail = self.detail(functional.pixel_unshuffle(images - functional.interpolate(low, scale_factor=2.0), 4))
        first = self.stem(images)
        second = self.mid(first)
        third = self.reduce16(self.deep(second))

        def join(fine: torch.Tensor, coarse: torch.Tensor) -> torch.Tensor:
            return torch.cat((fine, functional.interpolate(coarse, scale_factor=2.0, mode="nearest")), 1)

        level16 = self.join16(join(third, self.context(third)))
        level8 = self.join8(join(self.reduce8(second), level16))
        level4 = self.join4(join(torch.cat((detail, self.reduce4(first)), 1), level8))
        level8 = self.refine8(torch.cat((level8, self.feedback8(level4)), 1))
        level16 = self.refine16(torch.cat((level16, self.feedback16(level8)), 1))
        level32 = functional.avg_pool2d(level16, 2)
        level32 = level32 + self.expand32(level32)
        return [head(level) for head, level in zip(self.heads, (level4, level8, level16, level32), strict=True)]


def load_field_release(path: str | Path, model: FieldWide, names: list[str]) -> None:
    """Restore release weights and transfer classification rows by name."""
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        payload = archive.read("weights.bin")
    if hashlib.sha256(payload).hexdigest() != manifest["payload_sha256"]:
        msg = "VV Field payload checksum mismatch"
        raise ValueError(msg)
    record = torch.load(BytesIO(payload), map_location="cpu", weights_only=True)
    if record.get("magic") != "vv-field-transport/1" or record.get("format") != "vv-field-wide/1":
        msg = "Unsupported VV Field release"
        raise ValueError(msg)
    state = {}
    for key, item in record["weights"].items():
        value = item
        if isinstance(item, tuple):
            shape, scale, packed = item
            if len(shape) != 4 or packed.dtype != torch.uint8 or scale.shape != (shape[0], 1):
                msg = f"Invalid VV Field weight: {key}"
                raise ValueError(msg)
            if packed.shape != ((int(np.prod(shape)) + 1) // 2, 3):
                msg = f"Invalid VV Field packed size: {key}"
                raise ValueError(msg)
            parts = packed.numpy().astype(np.int32)
            codes = np.stack((parts[:, 0] | ((parts[:, 1] & 15) << 8), (parts[:, 2] << 4) | (parts[:, 1] >> 4)), 1)
            if codes.max() > 4094 or not torch.isfinite(scale).all() or not (scale > 0).all():
                msg = f"Invalid VV Field packed values: {key}"
                raise ValueError(msg)
            values = (codes.reshape(-1)[: int(np.prod(shape))] - 2047).astype(np.float32).reshape(shape[0], -1)
            value = torch.from_numpy((values * scale.numpy()).reshape(shape))
        if not isinstance(value, torch.Tensor) or not torch.isfinite(value).all():
            msg = f"Invalid VV Field tensor: {key}"
            raise ValueError(msg)
        state[key] = value
    original_names = list(record["names"])
    expected = model.state_dict()
    if state.keys() != expected.keys():
        msg = "VV Field state keys do not match the network"
        raise ValueError(msg)
    for key, value in state.items():
        if ".detect.1." in key:
            for index, name in enumerate(names):
                if name in original_names:
                    expected[key][index].copy_(value[original_names.index(name)])
        else:
            if value.shape != expected[key].shape or value.dtype != expected[key].dtype:
                msg = f"VV Field tensor shape or dtype mismatch: {key}"
                raise ValueError(msg)
            expected[key].copy_(value)
    model.load_state_dict(expected, strict=True)


def field_targets(boxes: np.ndarray, labels: np.ndarray, image_size: tuple[int, int], classes: int) -> np.ndarray:
    """Encode annotated boxes into the four dense feature grids."""
    image_height, image_width = image_size
    total = sum((image_height // stride) * (image_width // stride) for stride in FieldWide.steps)
    output = np.zeros((classes + 6, total), dtype=np.float32)
    offset = 0
    for stride, (lower, upper) in zip(FieldWide.steps, FieldWide.bands, strict=True):
        rows_count, cols_count = image_height // stride, image_width // stride
        plane = output[:, offset : offset + rows_count * cols_count].reshape(-1, rows_count, cols_count)
        offset += rows_count * cols_count
        plane[-1] = 1
        if not len(boxes):
            continue
        width = boxes[:, 2] - boxes[:, 0]
        height = boxes[:, 3] - boxes[:, 1]
        extent = np.sqrt(np.maximum(width * height, 0))
        center_x = (boxes[:, 0] + boxes[:, 2]) * (0.5 / stride)
        center_y = (boxes[:, 1] + boxes[:, 3]) * (0.5 / stride)
        keep = (extent >= lower) & (extent < upper) & (width >= 2) & (height >= 2)
        keep &= (center_x >= 0) & (center_x < cols_count) & (center_y >= 0) & (center_y < rows_count)
        class_ids, width, height, center_x, center_y = [v[keep] for v in (labels, width, height, center_x, center_y)]
        shifts = np.array([-1, 0, 1])
        col = center_x[:, None].astype(int) + np.tile(shifts, 3)
        row = center_y[:, None].astype(int) + np.repeat(shifts, 3)
        dx, dy = center_x[:, None] - col - 0.5, center_y[:, None] - row - 0.5
        distance = dx * dx + dy * dy
        valid = (col >= 0) & (col < cols_count) & (row >= 0) & (row < rows_count) & (distance <= 2.25)
        valid &= np.abs(dx) < np.clip(width[:, None] / (stride * 2.5), 0.62, 1.5)
        valid &= np.abs(dy) < np.clip(height[:, None] / (stride * 2.5), 0.62, 1.5)
        objects, positions = np.nonzero(valid)
        order = np.argsort(distance[objects, positions], kind="stable")
        objects, positions = objects[order], positions[order]
        _, unique = np.unique(row[objects, positions] * cols_count + col[objects, positions], return_index=True)
        objects, positions = objects[unique], positions[unique]
        cols, rows = col[objects, positions], row[objects, positions]
        plane[class_ids[objects].astype(int), rows, cols] = 1
        plane[-6:, rows, cols] = np.stack(
            (
                dx[objects, positions],
                dy[objects, positions],
                np.log(width[objects] / (stride * 6)),
                np.log(height[objects] / (stride * 6)),
                np.exp(-0.6 * distance[objects, positions]),
                np.ones(len(objects)),
            )
        )
    return output


def field_loss(outputs: list[tuple[torch.Tensor, torch.Tensor]], target: torch.Tensor) -> torch.Tensor:
    """Compute the original classification, geometry and quality loss."""
    scores, boxes = [torch.cat([item.flatten(2) for item in level], 2).float() for level in zip(*outputs, strict=True)]
    truth, mass, mask = target[:, -6:-2], target[:, -2], target[:, -1]
    binary = target[:, :-6]

    def edges(values: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        radius = values[:, 2:4].clamp(-5, 5).exp() * 3
        return values[:, :2] - radius, values[:, :2] + radius

    def area(values: torch.Tensor) -> torch.Tensor:
        return values[:, 0] * values[:, 1]

    left, right = edges(boxes)
    target_left, target_right = edges(truth)
    intersection = area((torch.minimum(right, target_right) - torch.maximum(left, target_left)).clamp(min=0))
    union = (area(right - left) + area(target_right - target_left) - intersection).clamp(min=1e-6)
    enclosure = area(torch.maximum(right, target_right) - torch.minimum(left, target_left)).clamp(min=1e-6)
    iou = intersection / union
    giou = iou - (enclosure - union) / enclosure
    quality = iou.detach().clamp(0, 1)
    target_score = binary * (0.2 + 0.8 * quality[:, None])
    cross_entropy = functional.binary_cross_entropy_with_logits(scores, target_score, reduction="none")
    modulation = (scores.sigmoid() - target_score).square()
    classification = (
        cross_entropy * (modulation * (mask[:, None] - binary) + binary * (modulation + 0.1) * mass[:, None])
    ).sum()
    quality_loss = functional.binary_cross_entropy_with_logits(boxes[:, 4], quality, reduction="none")
    offset_loss = functional.smooth_l1_loss(boxes[:, :4], truth, reduction="none", beta=0.25).sum(1)
    localization = ((2 * (1 - giou) + 0.5 * offset_loss + quality_loss) * mass).sum()
    return (classification + localization) / mass.sum().clamp(min=1)


def field_decode(
    outputs: list[tuple[torch.Tensor, torch.Tensor]], limit: int = 800
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Decode and rank dense predictions before class-aware suppression."""
    all_boxes, all_labels, all_scores, all_ranked = [], [], [], []
    for stride, (logits, geometry) in zip(FieldWide.steps, outputs, strict=True):
        batch, classes, height, width = logits.shape
        scores = logits.sigmoid() * geometry[:, 4:5].sigmoid()
        maxima = scores.amax(dim=1, keepdim=True)
        ranked = scores * torch.where(maxima == functional.max_pool2d(maxima, 3, 1, 1), 1.0, 0.25)
        ranking, indices = ranked.flatten(1).topk(min(limit, classes * height * width))
        cells = indices % (height * width)
        selected = geometry.flatten(2).gather(2, cells[:, None].expand(-1, 5, -1))
        centers = (torch.stack((cells % width, cells // width), dim=1) + 0.5 + selected[:, :2].clamp(-3, 3)) * stride
        radius = selected[:, 2:4].clamp(-5, 5).exp() * (3 * stride)
        boxes = torch.cat((centers - radius, centers + radius), dim=1).transpose(1, 2)
        all_boxes.append(boxes)
        all_labels.append(indices // (height * width))
        all_scores.append(scores.flatten(1).gather(1, indices))
        all_ranked.append(ranking)
    boxes = torch.cat(all_boxes, 1)
    labels = torch.cat(all_labels, 1)
    scores = torch.cat(all_scores, 1)
    ranking = torch.cat(all_ranked, 1)
    indices = ranking.topk(min(limit, ranking.shape[1]), dim=1).indices
    return boxes.gather(1, indices[:, :, None].expand(-1, -1, 4)), labels.gather(1, indices), scores.gather(1, indices)
