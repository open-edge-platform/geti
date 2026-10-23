# Copyright (C) 2024-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""getitune tile dataset."""

from __future__ import annotations

import logging
import logging as log
from typing import TYPE_CHECKING, Callable

import torch
from getidata.fields import Subset, SubsetField
from getidata.fields.datasets import TileInfo
from getidata.filtering.filter_registry import create_filtering_transform
from getidata.tiling.tiler_registry import TilingConfig, create_tiling_transform
from torchvision import tv_tensors

from getitune.data.augmentation.pipeline import CPUAugmentationPipeline
from getitune.data.entity import empty_polygons
from getitune.data.entity.sample import (
    BaseSample,
    DetectionSample,
    InstanceSegmentationPolygonSample,
    InstanceSegmentationSample,
)
from getitune.data.entity.tile import (
    TileBatchDetDataEntity,
    TileBatchInstSegDataEntity,
    TileBatchSegDataEntity,
    TileDetDataEntity,
    TileInstSegDataEntity,
    TileSegDataEntity,
)
from getitune.data.utils.structures.mask.mask_util import RLEMasks
from getitune.data.utils.utils import fill_null_annotation_lists as _fill_null_annotation_lists
from getitune.types.task import TaskType

from .base import VisionDataset, _ensure_chw_format
from .instance_segmentation import InstanceSegDataset

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from getitune.config.data import TileConfig
    from getitune.data.dataset.detection import DetectionDataset
    from getitune.data.dataset.segmentation import SegmentationDataset


# ruff: noqa: SLF001
# NOTE: Disable private-member-access (SLF001).
# This is a workaround so we could apply the same transforms to tiles as the original dataset.


def _first_subset(dm_subset) -> Subset:  # noqa: ANN001
    """Read the subset of the first row from the dataframe.

    Indexing the dataset instead would build a whole sample, which for instance segmentation rasterizes every
    instance mask at full image size (gigabytes for a 20 MP image) just to read one enum.
    """
    column = next(name for name, attr in dm_subset.schema.attributes.items() if isinstance(attr.field, SubsetField))
    return Subset[dm_subset.df[column][0]]


class TileDatasetFactory:
    """getitune tile dataset factory."""

    @classmethod
    def create(
        cls,
        dataset: VisionDataset,
        tile_config: TileConfig,
    ) -> VisionDataset:
        """Create a tile dataset based on the task type and subset type.

        NOte: All task utilize the same TileTrainDataset for training.
              In testing, we use different tile dataset for different task
              type due to different annotation format and data entity.

        Args:
            task (TaskType): getitune task type.
            dataset (VisionDataset): getitune dataset.
            tile_config (TilerConfig): Tile configuration.

        Returns:
            TileDataset: Tile dataset.
        """
        subset = _first_subset(dataset.dm_subset)  # type: ignore[attr-defined]
        logger.info(
            "Tiling %s subset with tile_size=%s overlap=%s min_object_ratio_thr=%s iou_threshold=%s "
            "max_num_instances=%s sampling_ratio=%s tile_inference_batch_size=%s with_full_img=%s",
            getattr(subset, "name", subset),
            tile_config.tile_size,
            tile_config.overlap,
            tile_config.min_object_ratio_thr,
            tile_config.iou_threshold,
            tile_config.max_num_instances,
            tile_config.sampling_ratio,
            tile_config.tile_inference_batch_size,
            tile_config.with_full_img,
        )
        # Instance segmentation tiles polygons and rasterizes masks per tile (see ``InstanceSegDataset.use_polygons``).
        if isinstance(dataset, InstanceSegDataset):
            # Tile masks stay at tile size. The whole-image tile (`with_full_img`) is as large as the source image, so
            # it is rasterized at the model size like an untiled sample: a 20 MP image with hundreds of instances would
            # otherwise need gigabytes of full-size masks per data loader worker.
            dataset.use_polygons(
                mask_resize=dataset._mask_resize,
                mask_resize_min_pixels=tile_config.tile_size[0] * tile_config.tile_size[1],
            )
        if subset == Subset.TRAINING:
            dm_dataset = dataset.dm_subset
            dm_dataset = dm_dataset.transform(  # type: ignore[attr-defined]
                create_tiling_transform(
                    TilingConfig(
                        tile_height=tile_config.tile_size[0],
                        tile_width=tile_config.tile_size[1],
                        overlap_x=tile_config.overlap,
                        overlap_y=tile_config.overlap,
                        include_full_image=tile_config.with_full_img,
                    ),
                    threshold_drop_ann=tile_config.min_object_ratio_thr,
                ),
                dtype=dm_dataset.dtype,  # type: ignore[attr-defined]
            )
            dm_dataset = dm_dataset.transform(create_filtering_transform(), dtype=dm_dataset.dtype)  # type: ignore[attr-defined]
            dataset.dm_subset = dm_dataset
            return dataset

        if dataset.task_type == TaskType.DETECTION:
            return TileDetTestDataset(dataset, tile_config, subset)
        if dataset.task_type == TaskType.INSTANCE_SEGMENTATION:
            return TileInstSegTestDataset(dataset, tile_config, subset)
        if dataset.task_type == TaskType.SEMANTIC_SEGMENTATION:
            return TileSemanticSegTestDataset(dataset, tile_config, subset)

        msg = f"Unsupported task type: {dataset.task_type} for tiling"
        raise NotImplementedError(msg)


class TileDataset(VisionDataset):
    """getitune tile dataset base class.

    Args:
        dataset (VisionDataset): getitune dataset.
        tile_config (TilerConfig): Tile configuration.
    """

    def __init__(self, dataset: VisionDataset, tile_config: TileConfig, subset: Subset) -> None:
        super().__init__(
            dataset.dm_subset,
            dataset.transforms,
            dataset.max_refetch,
        )
        # Sanitize once up front: `self.dm_subset` is fixed for the lifetime of this
        # dataset, and `.slice(...)` on an already-null-filled dataframe never
        # reintroduces nulls, so there is no need to re-sanitize on every
        # `get_tiles()` call (which runs once per image, per epoch, during eval).
        self.dm_subset = _fill_null_annotation_lists(self.dm_subset)
        self.tile_config = tile_config
        self._dataset = dataset
        self._subset = subset
        self._tiling_config = TilingConfig(
            tile_height=tile_config.tile_size[0],
            tile_width=tile_config.tile_size[1],
            overlap_x=tile_config.overlap,
            overlap_y=tile_config.overlap,
        )
        self._tiling_transform = create_tiling_transform(
            self._tiling_config, threshold_drop_ann=tile_config.min_object_ratio_thr
        )
        self._filtering_transform = create_filtering_transform()

        # LabelInfo differs from SegLabelInfo, thus we need to update it for semantic segmentation.
        if self.label_info != dataset.label_info:
            msg = (
                "Replace the label info to match the dataset's label info",
                "as there is a mismatch between the dataset and the tile dataset.",
            )
            log.warning(msg)
            self.label_info = dataset.label_info

        # Intensity mapping + Resize can run on the device instead of in the worker, so raw pixels
        # travel unchanged. The device pipeline is built from the same transforms as the worker one.
        self.device_preprocess: CPUAugmentationPipeline | None = (
            self.transforms
            if isinstance(self.transforms, CPUAugmentationPipeline) and self.transforms.is_intensity_resize_only()
            else None
        )

    def __len__(self) -> int:
        return len(self._dataset)

    def _apply_transforms(self, entity: BaseSample) -> BaseSample | None:
        # Only raw integer tiles are deferred; float tiles (e.g. float storage) keep the CPU path.
        if self.device_preprocess is not None and not entity.image.is_floating_point():
            return entity
        return super()._apply_transforms(entity)

    @property
    def collate_fn(self) -> Callable:
        """Collate function from the original dataset."""
        return self._dataset.collate_fn

    def _get_item_impl(self, index: int) -> BaseSample | None:
        """Get item implementation from the original dataset."""
        return self._dataset._get_item_impl(index)

    def _prepare_tile(self, tile: BaseSample) -> BaseSample:
        """Hook to turn a tile read from the tiled subset into the sample the transforms expect."""
        return tile

    def _full_image_tiles(
        self,
        parent_slice_ds,  # noqa: ANN001
        parent_idx: int,
        source_image: torch.Tensor | None = None,
    ) -> list[BaseSample]:
        """Build one synthetic tile that covers the whole source image.

        Used when tiling produced no tile (so the tile merger still sees one tile per source image and ``img_infos``
        and ``img_ids`` stay consistent), and when ``with_full_img`` adds the whole image to the regular tiles.

        Args:
            parent_slice_ds: One-item dataset holding the source image.
            parent_idx: Index of the source image.
            source_image: The already decoded source image in CHW format. Without it the image is decoded here.
        """
        tile_entities: list[BaseSample] = []
        for raw_item in parent_slice_ds:
            if source_image is not None:
                # A copy, so the transforms of this tile cannot change the pixels the regular tiles are cropped from.
                raw_item.image = source_image.clone()
            raw_item = self._prepare_tile(raw_item)  # noqa: PLW2901
            raw_item.image = _ensure_chw_format(raw_item.image)
            img = raw_item.img_info
            tile_info = TileInfo(
                source_sample_idx=parent_idx,
                x=0,
                y=0,
                width=img.img_shape[1],
                height=img.img_shape[0],
            )
            object.__setattr__(raw_item, "tile", tile_info)
            transformed = self._apply_transforms(raw_item)
            if transformed is None:
                continue
            # Undo transform corruption of empty tensors (e.g. `Resize`
            # turns ``(0,4)`` into ``(1,0)``). Only detection / instance
            # segmentation samples carry `bboxes`/`label` fields.
            if (
                isinstance(
                            transformed,
                            (DetectionSample, InstanceSegmentationSample, InstanceSegmentationPolygonSample),
                        )
                and transformed.label is not None
                and len(transformed.label) == 0
            ):
                shape = transformed.img_info.img_shape
                transformed.bboxes = tv_tensors.BoundingBoxes(
                    torch.zeros((0, 4), dtype=torch.float32),
                    format=tv_tensors.BoundingBoxFormat.XYXY,
                    canvas_size=shape,
                    dtype=torch.float32,
                )
                # Keep the sample's label dtype so later concatenation (e.g. Mosaic/MixUp)
                # does not mix dtypes; torch cannot promote uint16 with other integer types.
                transformed.label = torch.zeros(0, dtype=transformed.label.dtype)
                        if getattr(transformed, "polygons", None) is not None:
                            # ``(0, 0, 2)`` is as fragile through Resize as ``(0, 4)``.
                            transformed.polygons = empty_polygons(shape)
            tile_entities.append(transformed)
        return tile_entities

    def get_tiles(
        self,
        parent_idx: int,
    ) -> list[BaseSample]:
        """Retrieves tiles from the given image and dataset item.

        Args:
            image (np.ndarray): The input image.
            item (DatasetItem): The dataset item.
            parent_idx (int): The parent index. This is to keep track of the original dataset item index for merging.

        Returns:
            A tuple containing two lists:
            - tile_entities (list[BaseSample]): List of tile entities.
        """
        parent_slice_ds = self.dm_subset.slice(parent_idx, 1)  # type: ignore[attr-defined]
        tile_ds = parent_slice_ds.transform(  # type: ignore[attr-defined]
            self._tiling_transform,
            dtype=parent_slice_ds.dtype,  # type: ignore[attr-defined]
        )

        if self._subset == Subset.VALIDATION:
            # NOTE: filter validation tiles with annotations only to avoid evaluation on empty tiles.
            tile_ds = tile_ds.transform(self._filtering_transform, dtype=parent_slice_ds.dtype)  # type: ignore[attr-defined]

            # if tile dataset is empty (or the filtering transform returned None because the
            # source image has no annotations at all) it means objects are too big to fit in
            # any tile, or there are no objects to fit; in this case include the full image.
            if tile_ds is None or len(tile_ds) == 0:
                return self._full_image_tiles(parent_slice_ds, parent_idx)

        # First, to match Model API's tiler, whose saliency merge assumes the full image is the first tile.
        tile_entities: list[BaseSample] = []
        # Decode the source image once and crop every tile from it. Reading `tile.image` lazily would re-decode the
        # whole source for each tile and keep each decoded copy alive through the tile's transform chain.
        source_image = _ensure_chw_format(parent_slice_ds[0].image)
        if self.tile_config.with_full_img:
            tile_entities += self._full_image_tiles(parent_slice_ds, parent_idx, source_image)
        for tile in tile_ds:
            info = tile.tile
            # `clone` so the tile does not pin the source image.
            tile.image = source_image[:, info.y : info.y + info.height, info.x : info.x + info.width].clone()
            tile = self._prepare_tile(tile)  # noqa: PLW2901
            # apply the same transforms as the original dataset
            object.__setattr__(tile.tile, "source_sample_idx", parent_idx)  # pyrefly: ignore[missing-attribute]
            transformed_tile = self._apply_transforms(tile)
            if transformed_tile is None:
                msg = "Transformed tile is None"
                raise RuntimeError(msg)
            tile_entities.append(transformed_tile)
        return tile_entities


class TileDetTestDataset(TileDataset):
    """getitune tile detection test dataset.

    TileDetTestDataset wraps a list of tiles (DetDataEntity) into a single TileDetDataEntity for testing/predicting.

    Args:
        dataset (DetectionDataset): getitune detection dataset.
        tile_config (TilerConfig): Tile configuration.
    """

    def __init__(self, dataset: DetectionDataset, tile_config: TileConfig, subset: Subset) -> None:
        super().__init__(dataset, tile_config, subset)

    @property
    def collate_fn(self) -> Callable:
        """Collate function for tile detection test dataset."""
        return TileBatchDetDataEntity.collate_fn

    def _get_item_impl(self, index: int) -> TileDetDataEntity:  # type: ignore[override]
        """Get item implementation.

        Transform a single dataset item to multiple tiles using Datumaro tiling plugin, and
        wrap tiles into a single TileDetDataEntity.

        Args:
            index (int): Index of the dataset item.

        Returns:
            TileDetDataEntity: tile detection data entity that wraps a list of detection data entities.

        Note:
            Ignoring [override] check is necessary here since VisionDataset._get_item_impl exclusively permits
            the return of BaseSample. Nevertheless, in instances involving tiling, it becomes
            imperative to encapsulate tiles within a unified entity, namely TileDetDataEntity.
        """
        item = self.dm_subset[index]
        tile_entities = self.get_tiles(index)

        return TileDetDataEntity(
            num_tiles=len(tile_entities),
            entity_list=tile_entities,
            ori_img_info=item.img_info,  # type: ignore[attr-defined]
            ori_bboxes=item.bboxes,  # type: ignore[attr-defined]
            ori_labels=item.label,  # type: ignore[attr-defined]
        )


class TileInstSegTestDataset(TileDataset):
    """getitune tile inst-seg test dataset.

    TileDetTestDataset wraps a list of tiles (TorchDataItem) into a single TileDetDataEntity
    for testing/predicting.

    Args:
        dataset (InstanceSegDataset): getitune inst-seg dataset.
        tile_config (TilerConfig): Tile configuration.
    """

    def __init__(self, dataset: InstanceSegDataset, tile_config: TileConfig, subset: Subset) -> None:
        super().__init__(dataset, tile_config, subset)

    @property
    def collate_fn(self) -> Callable:
        """Collate function for tile inst-seg test dataset."""
        return TileBatchInstSegDataEntity.collate_fn

    def _get_item_impl(self, index: int) -> TileInstSegDataEntity:  # type: ignore[override]
        """Get item implementation.

        Transform a single dataset item to multiple tiles using Datumaro tiling plugin, and
        wrap tiles into a single TileInstSegDataEntity.

        Args:
            index (int): Index of the dataset item.

        Returns:
            TileInstSegDataEntity: tile inst-seg data entity that wraps a list of inst-seg data entities.

        Note:
            Ignoring [override] check is necessary here since VisionDataset._get_item_impl exclusively permits
            the return of BaseSample. Nevertheless, in instances involving tiling, it becomes
            imperative to encapsulate tiles within a unified entity, namely TileInstSegDataEntity.
        """
        item = self.dm_subset[index]
        tile_entities = self.get_tiles(index)

        if isinstance(item, InstanceSegmentationPolygonSample):
            # Ground truth as RLE straight from the polygons: no dense (N, H, W) masks, which for a 20 MP image with
            # hundreds of instances are gigabytes. The IS metric consumes RLE directly.
            ori_masks = RLEMasks.from_polygons(item.polygons, (item.dm_image_info.height, item.dm_image_info.width))
        else:
            ori_masks = item.masks  # type: ignore[attr-defined]

        return TileInstSegDataEntity(
            num_tiles=len(tile_entities),
            entity_list=tile_entities,
            ori_img_info=item.img_info,  # type: ignore[attr-defined]
            ori_bboxes=item.bboxes,  # type: ignore[attr-defined]
            ori_labels=item.label,  # type: ignore[attr-defined]
            ori_masks=getattr(item, "masks", None),
            ori_polygons=getattr(item, "polygons", None),
        )

    def _prepare_tile(self, tile: BaseSample) -> BaseSample:
        if isinstance(tile, InstanceSegmentationPolygonSample):
            return tile.to_instance_segmentation_sample(
                with_annotations=False
            )  # only the image is run through the model
        return tile


class TileSemanticSegTestDataset(TileDataset):
    """getitune tile semantic-seg test dataset.

    TileSemanticSegTestDataset wraps a list of tiles (SegDataEntity) into a single TileSegDataEntity
    for testing/predicting.

    Args:
        dataset (SegmentationDataset): getitune semantic-seg dataset.
        tile_config (TilerConfig): Tile configuration.
    """

    def __init__(self, dataset: SegmentationDataset, tile_config: TileConfig, subset: Subset) -> None:
        super().__init__(dataset, tile_config, subset)

    @property
    def collate_fn(self) -> Callable:
        """Collate function for tile detection test dataset."""
        return TileBatchSegDataEntity.collate_fn

    def _get_item_impl(self, index: int) -> TileSegDataEntity:  # type: ignore[override]
        """Get item implementation.

        Transform a single dataset item to multiple tiles using Datumaro tiling plugin, and
        wrap tiles into a single TileSegDataEntity.

        Args:
            index (int): Index of the dataset item.

        Returns:
            TileSegDataEntity: tile semantic-seg data entity that wraps a list of semantic-seg data entities.
        """
        item = self.dm_subset[index]
        tile_entities = self.get_tiles(index)

        return TileSegDataEntity(
            num_tiles=len(tile_entities),
            entity_list=tile_entities,
            ori_img_info=item.img_info,  # type: ignore[attr-defined]
            ori_masks=item.masks,  # type: ignore[attr-defined]
        )
