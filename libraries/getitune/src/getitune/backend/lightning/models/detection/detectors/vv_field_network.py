"""VV Field Wide detection network."""

from __future__ import annotations

import hashlib
import json
from io import BytesIO
from typing import TYPE_CHECKING, cast
from zipfile import ZipFile

import numpy as np
import timm
import torch
from timm.models.hgnet import StemV2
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


def _v04_conv(
    in_channels: int,
    out_channels: int,
    kernel_size: int = 1,
    stride: int = 1,
    groups: int = 1,
    active: bool = True,
) -> nn.Sequential:
    layers: list[nn.Module] = [
        nn.Conv2d(in_channels, out_channels, kernel_size, stride, kernel_size // 2, groups=groups, bias=False),
        nn.BatchNorm2d(out_channels),
    ]
    if active:
        layers.append(nn.SiLU())
    return nn.Sequential(*layers)


class FieldV04Stem(nn.Module):
    """HGNetv2 stem with the release's max-pooling border semantics."""

    def __init__(self) -> None:
        super().__init__()
        stem = StemV2(in_chs=3, mid_chs=24, out_chs=32, use_lab=True)
        self.stem1 = stem.stem1
        self.stem2a = stem.stem2a
        self.stem2b = stem.stem2b
        self.stem3 = stem.stem3
        self.stem4 = stem.stem4
        self.pool = stem.pool

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        """Preserve negative boundary activations when pooling."""
        features = self.stem1(inputs)
        peak = self.pool(functional.pad(features, (0, 1, 0, 1), value=float("-inf")))
        detail = self.stem2a(functional.pad(features, (0, 1, 0, 1)))
        detail = self.stem2b(functional.pad(detail, (0, 1, 0, 1)))
        return self.stem4(self.stem3(torch.cat((peak, detail), 1)))


class FieldV04Mix(nn.Module):
    """Spatial residual block used in VV Field v0.4."""

    def __init__(self, width: int) -> None:
        super().__init__()
        self.filter = nn.Sequential(
            _v04_conv(width, width * 2),
            _v04_conv(width * 2, width * 2, 5, groups=width * 2),
            _v04_conv(width * 2, width, active=False),
        )
        projection = cast("nn.Sequential", self.filter[-1])
        normalization = cast("nn.BatchNorm2d", projection[1])
        nn.init.constant_(normalization.weight, 0.3)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        """Apply the residual spatial mixer."""
        return inputs + self.filter(inputs)


class FieldV04Attention(nn.Module):
    """Six-head attention over the coarsest feature map."""

    def __init__(self, channels: int) -> None:
        super().__init__()
        self.proj = nn.Sequential(nn.LayerNorm(channels), nn.Linear(channels, channels * 3))
        self.mix = nn.Linear(channels, channels)
        self.ff = nn.Sequential(
            nn.LayerNorm(channels), nn.Linear(channels, 2 * channels), nn.SiLU(), nn.Linear(2 * channels, channels)
        )

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        """Exchange information between spatial tokens."""
        batch, tokens, channels = inputs.shape
        query, key, value = (
            self.proj(inputs).reshape(batch, tokens, 3, 6, channels // 6).permute(2, 0, 3, 1, 4).unbind()
        )
        attended = functional.scaled_dot_product_attention(query, key, value)
        inputs = inputs + self.mix(attended.transpose(1, 2).reshape(batch, tokens, channels))
        return inputs + self.ff(inputs)


class FieldV04Exchange(nn.Module):
    """Exchange image-level context across the four feature levels."""

    widths = (48, 96, 160, 224)

    def __init__(self) -> None:
        super().__init__()
        self.balance = nn.Parameter(torch.full((1, sum(self.widths[:-1]), 1, 1), -2.0))
        self.pre = _v04_conv(sum(self.widths), 192)
        self.pos = _v04_conv(192, 192, 3, groups=192, active=False)
        self.attend = nn.Sequential(FieldV04Attention(192), FieldV04Attention(192))
        self.control = nn.Conv2d(192, 2 * sum(self.widths), 1)
        nn.init.normal_(self.control.weight, std=0.003)
        if self.control.bias is not None:
            nn.init.zeros_(self.control.bias)

    def forward(self, levels: list[torch.Tensor]) -> list[torch.Tensor]:
        """Condition each feature map on the pooled image representation."""
        average = torch.cat(
            [
                functional.avg_pool2d(feature, scale, scale)
                for scale, feature in zip((8, 4, 2), levels[:-1], strict=True)
            ],
            1,
        )
        peak = torch.cat(
            [
                functional.max_pool2d(feature, scale, scale)
                for scale, feature in zip((8, 4, 2), levels[:-1], strict=True)
            ],
            1,
        )
        pooled = average + (peak - average) * self.balance.sigmoid()
        features = self.pre(torch.cat((pooled, levels[-1]), 1))
        features = features + self.pos(features)
        batch, channels, height, width = features.shape
        features = (
            self.attend(features.flatten(2).transpose(1, 2)).transpose(1, 2).reshape(batch, channels, height, width)
        )
        terms = self.control(features).split([2 * width for width in self.widths], 1)
        result = []
        for level, term in zip(levels, terms, strict=True):
            gain, bias = functional.interpolate(
                term, size=level.shape[-2:], mode="bilinear", align_corners=False
            ).chunk(2, 1)
            result.append(level * (1 + 0.5 * gain.tanh()) + 0.25 * bias)
        return result


class FieldV04Top(nn.Module):
    """Top-down feature fusion."""

    def __init__(self, in_channels: int, out_channels: int) -> None:
        super().__init__()
        self.up = _v04_conv(in_channels, out_channels)
        self.join = nn.Sequential(_v04_conv(out_channels * 2, out_channels), FieldV04Mix(out_channels))

    def forward(self, inputs: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
        """Fuse the finer level with upsampled context."""
        return self.join(
            torch.cat((inputs, functional.interpolate(self.up(source), scale_factor=2.0, mode="nearest")), 1)
        )


class FieldV04Bottom(nn.Module):
    """Bottom-up feature fusion."""

    def __init__(self, in_channels: int, out_channels: int) -> None:
        super().__init__()
        self.down = nn.Sequential(
            _v04_conv(in_channels, in_channels, 3, 2, groups=in_channels), _v04_conv(in_channels, out_channels)
        )
        self.join = nn.Sequential(
            _v04_conv(out_channels * 2, out_channels), FieldV04Mix(out_channels), FieldV04Mix(out_channels)
        )

    def forward(self, inputs: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
        """Fuse a coarser level with downsampled details."""
        return self.join(torch.cat((inputs, self.down(source)), 1))


class FieldV04Head(nn.Module):
    """Class logits and distributional box distances for one level."""

    def __init__(self, width: int, hidden: int, classes: int) -> None:
        super().__init__()
        self.attend = nn.Sequential(_v04_conv(width, hidden), FieldV04Mix(hidden))
        box = nn.Conv2d(hidden, 68, 1)
        semantic = nn.Conv2d(hidden, classes, 1)
        self.box = nn.Sequential(_v04_conv(hidden, hidden, 3, groups=4), box)
        self.semantic = nn.Sequential(_v04_conv(hidden, hidden, 3, groups=4), semantic)
        nn.init.normal_(box.weight, std=0.01)
        nn.init.normal_(semantic.weight, std=0.01)
        if semantic.bias is not None:
            nn.init.constant_(semantic.bias, -5.0)
        with torch.no_grad():
            if box.bias is not None:
                box.bias.copy_((-0.55 * (torch.arange(17) - 3.5).abs()).repeat(4))

    def forward(self, inputs: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Predict classification logits and distance distributions."""
        features = self.attend(inputs)
        return self.semantic(features), self.box(features)


class FieldV04(nn.Module):
    """VV Field v0.4 four-level detector."""

    widths = (48, 96, 160, 224)
    steps = (4, 8, 16, 32)
    mean: torch.Tensor
    std: torch.Tensor

    def __init__(self, classes: int) -> None:
        super().__init__()
        self.names_count = classes
        self.trunk = timm.create_model("hgnetv2_b1", pretrained=False, features_only=True)
        self.trunk.stem = FieldV04Stem()
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1) * 255)
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1) * 255)
        self.rgb = _v04_conv(48, 16)
        self.project = nn.ModuleList(
            nn.Sequential(_v04_conv(channels + (16 if index == 0 else 0), width), FieldV04Mix(width))
            for index, (channels, width) in enumerate(zip((64, 256, 512, 1024), self.widths, strict=True))
        )
        self.exchange = FieldV04Exchange()
        self.top = nn.ModuleList(
            FieldV04Top(source, target) for source, target in zip(self.widths[1:], self.widths[:-1], strict=True)
        )
        self.feedback = nn.ModuleList(
            FieldV04Bottom(source, target) for source, target in zip(self.widths[:-1], self.widths[1:], strict=True)
        )
        self.heads = nn.ModuleList(
            FieldV04Head(width, hidden, classes) for width, hidden in zip(self.widths, (48, 96, 160, 192), strict=True)
        )

    def forward(self, images: torch.Tensor) -> list[tuple[torch.Tensor, torch.Tensor]]:
        """Predict class logits and box distributions at four strides."""
        images = (images.float() - self.mean) / self.std
        low = functional.avg_pool2d(images, 2)
        detail = self.rgb(
            functional.pixel_unshuffle(images - functional.interpolate(low, scale_factor=2.0, mode="nearest"), 4)
        )
        maps = list(self.trunk(images))
        maps[0] = torch.cat((maps[0], detail), 1)
        features = self.exchange([layer(feature) for layer, feature in zip(self.project, maps, strict=True)])
        for index in (2, 1, 0):
            features[index] = self.top[index](features[index], features[index + 1])
        for index in (1, 2, 3):
            features[index] = self.feedback[index - 1](features[index], features[index - 1])
        return [head(feature) for head, feature in zip(self.heads, features, strict=True)]


def load_field_v04(path: str | Path, model: FieldV04, names: list[str]) -> None:
    """Load a v0.4 checkpoint and transfer matching class-specific head weights."""
    record = torch.load(path, map_location="cpu", weights_only=True)
    if not isinstance(record, dict) or record.get("format") != "vv-field-0.4.0" or record.get("version") != "0.4.0":
        msg = "Unsupported VV Field v0.4 checkpoint"
        raise ValueError(msg)
    categories = record.get("categories")
    weights = record.get("state")
    if not isinstance(categories, (list, tuple)) or not isinstance(weights, dict):
        msg = "Invalid VV Field v0.4 categories or state"
        raise TypeError(msg)
    if not categories or any(
        not isinstance(category, (list, tuple))
        or len(category) != 2
        or not isinstance(category[0], int)
        or not isinstance(category[1], str)
        or not category[1].strip()
        or category[1] != category[1].strip()
        for category in categories
    ):
        msg = "Invalid VV Field category metadata"
        raise ValueError(msg)
    original_names = [category[1] for category in categories]
    if len(set(original_names)) != len(original_names) or len({category[0] for category in categories}) != len(
        categories
    ):
        msg = "VV Field categories must have unique IDs and names"
        raise ValueError(msg)
    expected = model.state_dict()
    if weights.keys() != expected.keys():
        msg = "VV Field v0.4 checkpoint keys do not match the model"
        raise ValueError(msg)
    for key, value in weights.items():
        if not isinstance(value, torch.Tensor) or not torch.isfinite(value).all():
            msg = f"Invalid VV Field tensor: {key}"
            raise ValueError(msg)
        if ".semantic.1." in key:
            if (
                value.shape[0] != len(original_names)
                or value.shape[1:] != expected[key].shape[1:]
                or value.dtype != expected[key].dtype
            ):
                msg = f"Invalid VV Field classification tensor shape: {key}"
                raise ValueError(msg)
            for index, name in enumerate(names):
                if name in original_names:
                    expected[key][index].copy_(value[original_names.index(name)])
        else:
            if value.shape != expected[key].shape or value.dtype != expected[key].dtype:
                msg = f"VV Field tensor shape or dtype mismatch: {key}"
                raise ValueError(msg)
            if key in ("mean", "std") and not torch.equal(value, expected[key]):
                msg = f"Unexpected VV Field input normalization: {key}"
                raise ValueError(msg)
            expected[key].copy_(value)
    model.load_state_dict(expected, strict=True)


def field_v04_targets(
    boxes: np.ndarray, labels: np.ndarray, image_size: tuple[int, int], valid_size: tuple[int, int]
) -> tuple[np.ndarray, np.ndarray]:
    """Assign ground-truth objects to the four v0.4 prediction grids."""
    image_height, image_width = image_size
    valid_height, valid_width = valid_size
    ignored = boxes[((boxes[:, 2:] - boxes[:, :2]) < 2).any(1)]
    keep = ((boxes[:, 2:] - boxes[:, :2]) >= 2).all(1)
    boxes, labels = boxes[keep], labels[keep]
    sizes = boxes[:, 2:] - boxes[:, :2]
    centers = (boxes[:, 2:] + boxes[:, :2]) * 0.5
    scales = np.sqrt(np.maximum(sizes.prod(1), 0)) * 0.55 + sizes.max(1) * 0.45
    masks, matches = [], []
    start = 0
    for level, stride in enumerate(FieldV04.steps):
        rows, cols = image_height // stride, image_width // stride
        xs = (np.arange(cols) + 0.5) * stride
        ys = (np.arange(rows) + 0.5) * stride
        inside = (ys < valid_height)[:, None] & (xs < valid_width)[None, :]
        mask = inside.copy()
        for left, top, right, bottom in ignored:
            mask &= ~(((xs >= left) & (xs < right))[None, :] & ((ys >= top) & (ys < bottom))[:, None])
        eligible = ((scales >= stride * 3.1) | (level == 0)) & ((scales < stride * 10.0) | (level == 3))
        eligible &= (sizes.max(1) <= stride * 26) | (level == 3)
        objects = np.flatnonzero(eligible)
        if len(objects):
            shifts = np.arange(-1, 2)
            center = centers[objects] / stride
            col = center[:, 0, None].astype(int) + np.tile(shifts, 3)
            row = center[:, 1, None].astype(int) + np.repeat(shifts, 3)
            distance = (col + 0.5 - center[:, 0, None]) ** 2 + (row + 0.5 - center[:, 1, None]) ** 2
            fits = (col >= 0) & (row >= 0) & (col < cols) & (row < rows) & (distance < 2.5)
            fits &= inside[row.clip(0, rows - 1), col.clip(0, cols - 1)]
            point = np.stack((col + 0.5, row + 0.5), -1)
            distances = np.concatenate(
                (point - boxes[objects, None, :2] / stride, boxes[objects, None, 2:] / stride - point), -1
            )
            fits &= distances.min(-1) >= -0.98
            object_indices, positions = np.nonzero(fits)
            indices = row[object_indices, positions] * cols + col[object_indices, positions]
            priority = distance[object_indices, positions] + 0.025 * np.log1p(scales[objects[object_indices]] / stride)
            order = np.argsort(priority, kind="stable")
            selected = order[np.unique(indices[order], return_index=True)[1]]
            object_indices, positions = object_indices[selected], positions[selected]
            selected_objects = objects[object_indices]
            mask[row[object_indices, positions], col[object_indices, positions]] = True
            ratio = (scales[selected_objects] / (6 * stride)).clip(0.15, 6.0)
            quality = np.exp(-distance[object_indices, positions] * 0.58 - 0.7 * np.abs(np.log(ratio)))
            matches.append(
                np.column_stack(
                    (
                        indices[selected] + start,
                        labels[selected_objects],
                        selected_objects,
                        quality,
                        distances[object_indices, positions],
                    )
                )
            )
        masks.append(mask.ravel())
        start += rows * cols
    return np.concatenate(masks), (np.concatenate(matches, 0) if matches else np.empty((0, 8))).astype(np.float32)


def field_v04_loss(
    outputs: list[tuple[torch.Tensor, torch.Tensor]], mask: torch.Tensor, rows: torch.Tensor, progress: float = 1.0
) -> torch.Tensor:
    """Compute the v0.4 classification and distributional regression loss."""
    logits, boxes = [
        torch.cat([item.flatten(2).transpose(1, 2) for item in level], dim=1).float()
        for level in zip(*outputs, strict=True)
    ]
    batch, _, classes = logits.shape
    cell, label, obj = rows[:, :, :3].long().unbind(-1)
    mass, truth = rows[:, :, 3], rows[:, :, 4:]
    selected = cell * classes + label
    selected_logits = logits.reshape(batch, -1).gather(1, selected)
    geometry = boxes.gather(1, cell[..., None].expand(-1, -1, 68)).reshape(batch, -1, 4, 17)
    distances = (geometry.softmax(-1) * (torch.arange(17, device=geometry.device, dtype=torch.float32) - 1)).sum(-1)

    def area(values: torch.Tensor) -> torch.Tensor:
        size = (values[..., :2] + values[..., 2:]).clamp_min(0.0)
        return size[..., 0] * size[..., 1]

    intersection = area(torch.minimum(distances, truth))
    union = (area(distances) + area(truth) - intersection).clamp_min(0.0001)
    iou = (intersection / union).clamp(0, 1)
    giou = iou - 1 + union / area(torch.maximum(distances, truth)).clamp_min(0.0001)
    relative = mass * (0.20 + 0.80 * iou.detach()).pow(3) * (0.2 + 0.8 * selected_logits.sigmoid().detach()).sqrt()
    object_count = max(257, int(obj.max().item()) + 1)

    def by_object(values: torch.Tensor) -> torch.Tensor:
        return values.new_zeros(batch, object_count).scatter_add_(1, obj, values).gather(1, obj)

    aligned = relative / by_object(relative).clamp_min(1e-8)
    base = mass / by_object(mass).clamp_min(1e-8)
    weight = base.lerp(aligned, 0.75 * progress) * 4.0
    normalizer = weight.sum().clamp_min(4.0)
    negatives = functional.softplus(logits) * logits.sigmoid().square()
    negative_loss = (negatives.sum(-1) * mask).sum() - (
        negatives.reshape(batch, -1).gather(1, selected) * (mass > 0)
    ).sum()
    soft = (0.75 - 0.55 * progress) + (0.2 + 0.6 * progress) * iou.detach()
    classification = (
        0.75 * negative_loss
        + (functional.binary_cross_entropy_with_logits(selected_logits, soft, reduction="none") * weight).sum()
    ) / normalizer
    target = (truth + 1.0).clamp(0, 16)
    low = target.floor().long()
    high = (low + 1).clamp(max=16)
    log_probabilities = geometry.log_softmax(-1)
    cost_low = -log_probabilities.gather(-1, low[..., None]).squeeze(-1)
    cost_high = -log_probabilities.gather(-1, high[..., None]).squeeze(-1)
    distribution_loss = cost_low.lerp(cost_high, target - low.float()).mean(-1)
    regression = ((2.5 * (1 - giou) + 0.5 * distribution_loss) * weight).sum() / normalizer
    return classification + regression


def field_v04_decode(
    outputs: list[tuple[torch.Tensor, torch.Tensor]], limit: int = 800, valid_sizes: torch.Tensor | None = None
) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Decode the v0.4 distributional box predictions."""
    logits, geometry = [
        torch.cat([item.flatten(2).transpose(1, 2) for item in level], dim=1) for level in zip(*outputs, strict=True)
    ]
    batch, cells, classes = logits.shape
    centers, strides = [], []
    for stride, (scores, _) in zip(FieldV04.steps, outputs, strict=True):
        height, width = scores.shape[-2:]
        indices = torch.arange(height * width, device=logits.device)
        centers.append(torch.stack((indices % width, indices // width), 1).float().add(0.5) * stride)
        strides.append(indices.new_full((height * width,), stride, dtype=torch.float32))
    centers = torch.cat(centers)
    strides = torch.cat(strides)
    if valid_sizes is not None:
        logits = logits.masked_fill(~(centers[None] < valid_sizes[:, None, :]).all(-1)[:, :, None], -100.0)
    selected_scores, indices = logits.flatten(1).topk(min(limit, cells * classes))
    selected_cells = indices // classes
    distribution = geometry.gather(1, selected_cells[..., None].expand(-1, -1, 68)).reshape(batch, -1, 4, 17).float()
    distances = (distribution.softmax(-1) * (torch.arange(17, device=logits.device, dtype=torch.float32) - 1)).sum(-1)
    distances = distances * strides[selected_cells][..., None]
    points = centers[selected_cells]
    boxes = torch.cat((points - distances[:, :, :2], points + distances[:, :, 2:]), -1).clamp_min(0)
    if valid_sizes is not None:
        boxes = torch.minimum(boxes, valid_sizes.repeat(1, 2)[:, None])
    valid = (boxes[:, :, 2:] > boxes[:, :, :2]).all(-1)
    return boxes, indices % classes, selected_scores.masked_fill(~valid, -float("inf")).sigmoid()


def field_v04_valid_sizes(images: torch.Tensor) -> torch.Tensor:
    """Find right/bottom padding inserted by the model's 114-valued letterbox."""
    content = (images != 114).any(dim=1)
    rows = content.any(dim=2)
    columns = content.any(dim=1)
    row_indices = torch.arange(1, images.shape[2] + 1, device=images.device)
    column_indices = torch.arange(1, images.shape[3] + 1, device=images.device)
    heights = (rows * row_indices).amax(dim=1)
    widths = (columns * column_indices).amax(dim=1)
    heights = torch.where(heights > 0, heights, torch.full_like(heights, images.shape[2]))
    widths = torch.where(widths > 0, widths, torch.full_like(widths, images.shape[3]))
    return torch.stack((widths, heights), dim=1).to(dtype=images.dtype)


class FieldHead(nn.Module):
    """Classification and localization heads for one feature level."""

    def __init__(self, width: int, classes: int) -> None:
        super().__init__()
        detect_features = _conv(width, width)
        detect = nn.Conv2d(width, classes, 1)
        geometry_features = _conv(width, width)
        geometry = nn.Conv2d(width, 5, 1)
        self.detect = nn.Sequential(detect_features, detect)
        self.geom = nn.Sequential(geometry_features, geometry)
        if detect.bias is not None:
            nn.init.constant_(detect.bias, -4.6)
        nn.init.normal_(detect.weight, std=0.01)
        if geometry.bias is not None:
            nn.init.zeros_(geometry.bias)
        nn.init.normal_(geometry.weight, std=0.01)

    def forward(self, features: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """Predict class logits and box geometry."""
        return self.detect(features), self.geom(features)


class FieldWide(nn.Module):
    """Four-level VV Field network compatible with the public release."""

    steps = (4, 8, 16, 32)
    bands = ((0, 42), (32, 100), (80, 224), (176, float("inf")))
    mean: torch.Tensor
    std: torch.Tensor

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
        convolution = nn.Conv2d(96, 96, 3, padding=3, dilation=3, bias=False)
        normalization = nn.BatchNorm2d(96)
        self.expand32 = nn.Sequential(convolution, normalization)
        nn.init.zeros_(normalization.weight)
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
