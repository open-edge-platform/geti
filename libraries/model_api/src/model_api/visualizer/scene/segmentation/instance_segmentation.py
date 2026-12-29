"""Instance Segmentation Scene."""

# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from typing import TYPE_CHECKING, Union

import cv2
from PIL import Image

from model_api.models.result import InstanceSegmentationResult
from model_api.visualizer.defaults import DEFAULT_FONT_SIZE, DEFAULT_OUTLINE_WIDTH
from model_api.visualizer.layout import Flatten, HStack, Layout
from model_api.visualizer.primitive import BoundingBox, Label, Overlay, Polygon
from model_api.visualizer.scene import Scene
from model_api.visualizer.utils import get_label_color_mapping

if TYPE_CHECKING:
    from collections.abc import Mapping

    from model_api.visualizer.utils import Color


class InstanceSegmentationScene(Scene):
    """Instance Segmentation Scene.

    Args:
        image: Base image to draw on.
        result: Instance segmentation result to render.
        layout: Optional layout to use for rendering.
        scale: Scale factor applied to drawing sizes.
        label_colors: Optional mapping of label name to colour. Labels absent from the
            mapping keep their automatically assigned palette colour.
    """

    def __init__(
        self,
        image: Image,
        result: InstanceSegmentationResult,
        layout: Union[Layout, None] = None,
        scale: float = 1.0,
        label_colors: Union["Mapping[str, Color]", None] = None,
    ) -> None:
        self.color_per_label = get_label_color_mapping(result.label_names, overrides=label_colors)
        self.scale = scale
        super().__init__(
            base=image,
            label=self._get_labels(result),
            overlay=self._get_overlays(result),
            polygon=self._get_polygons(result),
            layout=layout,
        )

    def _get_labels(self, result: InstanceSegmentationResult) -> list[Label]:
        # add only unique labels
        labels = []
        for label_name in set(result.label_names):
            labels.append(
                Label(
                    label=label_name,
                    bg_color=self.color_per_label[label_name],
                    size=int(DEFAULT_FONT_SIZE * self.scale),
                ),
            )
        return labels

    def _get_polygons(self, result: InstanceSegmentationResult) -> list[Polygon]:
        # Tiled results carry crops. `result.masks` would build one full-image canvas per object (GBs on large images).
        if result.mask_crops is not None:
            masks = [(crop, (x0, y0)) for crop, x0, y0 in result.mask_crops]
        else:
            masks = [(mask, (0, 0)) for mask in result.masks]
        return [
            Polygon(
                mask=mask,
                offset=offset,
                color=self.color_per_label[label_name],
                outline_width=max(1, int(DEFAULT_OUTLINE_WIDTH * self.scale)),
            )
            for (mask, offset), label_name in zip(masks, result.label_names)
        ]

    def _get_bounding_boxes(self, result: InstanceSegmentationResult) -> list[BoundingBox]:
        bounding_boxes = []
        for bbox, label_name, score in zip(result.bboxes, result.label_names, result.scores):
            x1, y1, x2, y2 = bbox
            label = f"{label_name} ({score:.2f})"
            bounding_boxes.append(
                BoundingBox(
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    label=label,
                    color=self.color_per_label[label_name],
                    outline_width=max(1, int(DEFAULT_OUTLINE_WIDTH * self.scale)),
                    font_size=int(DEFAULT_FONT_SIZE * self.scale),
                ),
            )
        return bounding_boxes

    def _get_overlays(self, result: InstanceSegmentationResult) -> list[Overlay]:
        overlays = []
        if result.saliency_map is not None and len(result.saliency_map) > 0:
            labels_label_names_mapping = dict(zip(result.labels, result.label_names))
            for label, label_name in labels_label_names_mapping.items():
                saliency_map = result.saliency_map[label - 1]
                saliency_map = cv2.applyColorMap(saliency_map, cv2.COLORMAP_JET)
                saliency_map = cv2.cvtColor(saliency_map, cv2.COLOR_BGR2RGB)
                overlays.append(
                    Overlay(
                        saliency_map,
                        label=f"{label_name.title()} Saliency Map",
                        font_size=int(DEFAULT_FONT_SIZE * self.scale),
                    ),
                )
        return overlays

    @property
    def default_layout(self) -> Layout:
        # by default bounding box is not shown.
        return HStack(Flatten(Label, Polygon), Overlay)
