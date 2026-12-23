# Copyright (C) 2025-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Module for InstanceSegDataset."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import polars as pl
from getidata.fields import (
    BBoxField,
    InstanceMaskCallableField,
    InstanceMaskField,
    LabelField,
    MaskCallableField,
    MaskField,
    PolygonField,
)

from getitune import LabelInfo
from getitune.data.augmentation.pipeline import CPUAugmentationPipeline
from getitune.data.augmentation.transforms import CachedMosaic, Resize
from getitune.data.dataset.base import Transforms, VisionDataset
from getitune.data.entity.sample import InstanceSegmentationPolygonSample, InstanceSegmentationSample
from getitune.data.entity.utils import with_image_dtype
from getitune.types import TaskType

if TYPE_CHECKING:
    from getidata import Dataset

logger = logging.getLogger(__name__)


def _has_polygon_field(dm_subset: Dataset) -> list[str]:
    """Return attribute names whose Datumaro schema field is a :class:`PolygonField`."""
    attributes = getattr(getattr(dm_subset, "schema", None), "attributes", None) or {}
    return [name for name, attr in attributes.items() if isinstance(getattr(attr, "field", None), PolygonField)]


def _has_populated_polygons(dm_subset: Dataset, poly_cols: list[str]) -> bool:
    """Return True only when every annotated instance in the subset has a populated polygon.

    Requires at least one populated polygon across the subset and verifies that
    no row carries more annotated instances (via labels, bboxes, or masks) than
    populated polygons, so mixed mask+polygon subsets do not drop mask-only
    targets when switching to the polygon-only schema.
    """
    if not poly_cols:
        return False
    source_df = getattr(dm_subset, "df", None)
    if not isinstance(source_df, pl.DataFrame) or len(source_df) == 0 or poly_cols[0] not in source_df.columns:
        return True

    poly_col = poly_cols[0]
    poly_dtype = source_df.schema[poly_col]
    if isinstance(poly_dtype, pl.List) and isinstance(poly_dtype.inner, pl.List):
        poly_counts = source_df[poly_col].list.eval(pl.element().list.len().fill_null(0) >= 3).list.sum().fill_null(0)
    else:
        poly_counts = source_df[poly_col].list.len().fill_null(0)

    if bool((poly_counts == 0).all()):
        return False

    attributes = getattr(getattr(dm_subset, "schema", None), "attributes", None) or {}
    has_count_column = False
    for name, attr in attributes.items():
        field = getattr(attr, "field", None)
        if isinstance(field, (BBoxField, LabelField)) and name in source_df.columns:
            if isinstance(source_df.schema[name], pl.List):
                has_count_column = True
                inst_counts = source_df[name].list.len().fill_null(0)
                if bool((poly_counts < inst_counts).any()):
                    return False
        elif isinstance(field, InstanceMaskField):
            shape_col = f"{name}_shape"
            if shape_col in source_df.columns and isinstance(source_df.schema[shape_col], pl.List):
                has_count_column = True
                mask_counts = source_df[shape_col].list.first().fill_null(0)
                if bool((poly_counts < mask_counts).any()):
                    return False

    if not has_count_column:
        for name, attr in attributes.items():
            field = getattr(attr, "field", None)
            if (
                isinstance(field, (InstanceMaskCallableField, MaskCallableField, MaskField))
                and name in source_df.columns
            ):
                col_dtype = source_df.schema[name]
                has_mask = (
                    source_df[name].list.len().fill_null(0) > 0
                    if isinstance(col_dtype, pl.List)
                    else source_df[name].is_not_null()
                )
                if bool((has_mask & (poly_counts == 0)).any()):
                    return False

    return True


def _resolve_annotation_format(dm_subset: Dataset, requested: str) -> str:
    """Decide whether to use the polygon-native or mask schema.

    ``"auto"`` inspects the Datumaro schema for a populated :class:`PolygonField`
    column and falls back to masks when absent or all-empty, so mask-only
    datasets keep working unchanged.
    """
    if requested not in {"auto", "polygon", "mask"}:
        msg = f"Unsupported annotation_format={requested!r}; expected 'auto', 'polygon', or 'mask'."
        raise ValueError(msg)

    if requested == "mask":
        return "mask"

    poly_cols = _has_polygon_field(dm_subset)
    if requested == "polygon":
        if not poly_cols:
            msg = "annotation_format='polygon' requested but the subset has no PolygonField column."
            raise ValueError(msg)
        return "polygon"

    has_polygons = _has_populated_polygons(dm_subset, poly_cols)
    if not has_polygons:
        logger.debug("No populated polygon column found; falling back to the mask schema.")
    return "polygon" if has_polygons else "mask"


class InstanceSegDataset(VisionDataset):
    """Dataset class for instance segmentation tasks in getitune.

    This class handles loading images and their masks.

    Args:
        dm_subset (DmDataset): The subset of the dataset to use.
        transforms (Transforms, optional): Data transformations to be applied.
        task_type (TaskType, optional): The task type. Defaults to INSTANCE_SEGMENTATION.
        max_refetch (int, optional): Maximum number of times to refetch data. Defaults to 1000.
        storage_dtype (str): Storage dtype for image data (e.g. "uint8", "float32"). Defaults to "uint8".
        annotation_format (str): Annotation format ("auto", "polygon", or "mask"). Defaults to "auto".

    """

    def __init__(
        self,
        dm_subset: Dataset,
        transforms: Transforms | None = None,
        task_type: TaskType = TaskType.INSTANCE_SEGMENTATION,
        max_refetch: int = 1000,
        storage_dtype: str = "uint8",
        annotation_format: str = "auto",
    ) -> None:
        self.annotation_format = _resolve_annotation_format(dm_subset, annotation_format)
        base_type = (
            InstanceSegmentationPolygonSample if self.annotation_format == "polygon" else InstanceSegmentationSample
        )
        sample_type = with_image_dtype(base_type, storage_dtype)
        # Kept until ``use_polygons``: the mask-converted subset has no polygons any more.
        self._source_dm_subset: Dataset | None = None if self.annotation_format == "polygon" else dm_subset
        self._storage_dtype = storage_dtype
        self.rasterize_polygons = False
        self._mask_resize: Resize | CachedMosaic | None = None
        self._mask_resize_min_pixels = 0
        self._defer_masks = False
        dm_subset = dm_subset.convert_to_schema(sample_type)
        super().__init__(
            dm_subset=dm_subset,
            transforms=transforms,
            max_refetch=max_refetch,
        )

        labels = list(dm_subset.label_categories.labels)  # type: ignore[missing-attribute]
        self.label_info = LabelInfo(
            label_names=labels,
            label_groups=[labels],
            label_ids=[str(i) for i in range(len(labels))],
        )
        self._task_type = task_type
        if self.annotation_format != "polygon":
            self._configure_mask_resize()

    def _configure_mask_resize(self) -> None:
        """Pick how masks are rasterized from the leading transforms of the pipeline.

        The pipeline walks its transforms up to the first resize or mosaic. Zoom-out, IoU crop and sanitize before a
        ``Resize`` keep polygons, and masks are rasterized once at the resize (``_defer_masks``), so no full-size
        masks exist. Any other transform in between turns deferring off and falls back to rasterizing in
        ``_read_dm_item``. Zoom-out only defers before a crop: padding after a crop could reveal pixels the crop
        already removed.
        """
        if not isinstance(self.transforms, CPUAugmentationPipeline):
            return
        plan = self.transforms.mask_resize_plan
        if plan.resize is not None:
            self.use_polygons(mask_resize=plan.resize)
            # No polygon field in the source means nothing to defer.
            self._defer_masks = plan.defer_masks and self.rasterize_polygons

    def use_polygons(
        self,
        mask_resize: Resize | CachedMosaic | None = None,
        mask_resize_min_pixels: int = 0,
        *,
        rasterize: bool = True,
    ) -> None:
        """Read samples from polygons instead of from stored full-size masks.

        Tiling needs this: a tile's annotations must come from the tile's own clipped polygons. Rasterizing each
        instance at full image size first costs gigabytes for a 20 MP image with a few hundred instances.
        Does nothing to the source when it has no polygons (masks are then used as stored). Deferred rasterization
        (``_defer_masks``) stays as the pipeline set it when ``rasterize`` is True: tiles go through the same pipeline
        and need it as well.

        Args:
            mask_resize: Rasterize masks at the size this transform gives the image content (before padding) instead
                of the image size. Tiling leaves it unset for tiles, which are already small.
            mask_resize_min_pixels: Only samples with more pixels than this use ``mask_resize``. Tiling sets it to the
                tile area, so that only the whole-image tile (``with_full_img``) is rasterized at the model size.
            rasterize: Whether ``_read_dm_item`` should rasterize polygons into dense masks. Pass ``False`` to keep
                samples polygon-native (:class:`InstanceSegmentationPolygonSample`).
        """
        self._mask_resize = mask_resize
        self._mask_resize_min_pixels = mask_resize_min_pixels
        if not rasterize:
            self._defer_masks = False
        source = self._source_dm_subset
        if source is None:
            self.rasterize_polygons = rasterize
            return
        poly_cols = _has_polygon_field(source)
        if not poly_cols:
            self.rasterize_polygons = False
            self._defer_masks = False
            return
        has_mask_field = any(
            isinstance(attr.field, (InstanceMaskCallableField, InstanceMaskField, MaskCallableField, MaskField))
            for attr in source.schema.attributes.values()
        )
        if has_mask_field and not _has_populated_polygons(source, poly_cols):
            self.rasterize_polygons = False
            self._defer_masks = False
            return
        self.dm_subset = source.convert_to_schema(
            with_image_dtype(InstanceSegmentationPolygonSample, self._storage_dtype)
        )
        self._source_dm_subset = None
        self.rasterize_polygons = rasterize

    def _read_dm_item(self, index: int) -> InstanceSegmentationSample | InstanceSegmentationPolygonSample:
        item = super()._read_dm_item(index)
        if self._defer_masks:
            import torch
            from torchvision import tv_tensors

            info = item.dm_image_info  # pyrefly: ignore[missing-attribute]
            origin = torch.zeros((1, 2), dtype=torch.int64).as_subclass(tv_tensors.KeyPoints)
            origin.canvas_size = (info.height, info.width)
            object.__setattr__(item, "origin", origin)
            object.__setattr__(item, "_defer_masks", True)
            return item  # pyrefly: ignore[bad-return]
        if not self.rasterize_polygons:
            return item  # pyrefly: ignore[bad-return]
        mask_size = None
        if self._mask_resize is not None:
            info = item.dm_image_info  # pyrefly: ignore[missing-attribute]
            if info.height * info.width > self._mask_resize_min_pixels:
                mask_size = self._mask_resize.mask_content_size(info.height, info.width)
        return item.to_instance_segmentation_sample(mask_size=mask_size)  # pyrefly: ignore[missing-attribute]

    def get_idx_list_per_classes(self, use_string_label: bool = False) -> dict[int | str, list[int]]:
        """Get a dictionary mapping class labels (string or int) to lists of samples.

        Args:
            use_string_label (bool): If True, use string class labels as keys.
                If False, use integer indices as keys.
        """
        idx_list_per_classes: dict[int | str, list[int]] = {}
        for idx in range(len(self)):
            item = self.dm_subset[idx]
            labels = item.label.tolist()
            if use_string_label:
                labels = [self.label_info.label_names[label] for label in labels]
            for label in labels:
                if label not in idx_list_per_classes:
                    idx_list_per_classes[label] = []
                idx_list_per_classes[label].append(idx)
        return idx_list_per_classes

    @property
    def task_type(self) -> TaskType:
        """Getitune Task Type for the dataset.

        Returns:
            TaskType: The instance segmentation task type.
        """
        return self._task_type
