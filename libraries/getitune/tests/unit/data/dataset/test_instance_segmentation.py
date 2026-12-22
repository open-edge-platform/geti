"""Unit tests for instance segmentation dataset."""

from __future__ import annotations

from unittest.mock import Mock

import numpy as np
import polars as pl
import pytest
import torch
from getidata import Dataset
from getidata.categories import Colormap, LabelCategories, MaskCategories, RgbColor
from getidata.fields import ImageInfo as DmImageInfo
from getidata.fields import Subset
from torchvision import tv_tensors
from torchvision.transforms import v2

from getitune.data.augmentation.pipeline import CPUAugmentationPipeline, _IntensityAdapter
from getitune.data.augmentation.transforms import RandomIoUCrop, Resize
from getitune.data.dataset.base import _default_collate_fn
from getitune.data.dataset.instance_segmentation import InstanceSegDataset
from getitune.data.entity.sample import InstanceSegmentationPolygonSample, InstanceSegmentationSample


def test_zoom_and_crop_rasterize_only_at_resize() -> None:
    source = Dataset(InstanceSegmentationPolygonSample, categories={"label": LabelCategories(labels=("left", "right"))})
    polygons = np.empty(2, dtype=object)
    polygons[0] = np.array([[4, 4], [12, 4], [12, 12], [4, 12]], dtype=np.float32)
    polygons[1] = polygons[0] + [32, 0]
    source.append(
        InstanceSegmentationPolygonSample(
            image=tv_tensors.Image(torch.zeros(3, 32, 64, dtype=torch.uint8)),
            bboxes=torch.tensor([[4, 4, 12, 12], [36, 4, 44, 12]]),
            polygons=polygons,
            label=torch.tensor([0, 1]),
            dm_image_info=DmImageInfo(width=64, height=32),
            subset=Subset.TRAINING,
        ),
    )
    zoom = v2.RandomZoomOut(p=1.0)
    zoom.make_params = Mock(return_value={"padding": [8, 4, 8, 4]})
    crop = RandomIoUCrop()
    crop.make_params = Mock(
        return_value={
            "left": 40,
            "top": 4,
            "width": 32,
            "height": 32,
            "is_within_crop_area": torch.tensor([False, True]),
        },
    )
    pipeline = CPUAugmentationPipeline([zoom, crop, v2.SanitizeBoundingBoxes(), Resize(16)])
    dataset = InstanceSegDataset(source, pipeline)
    assert isinstance(dataset._read_dm_item(0), InstanceSegmentationPolygonSample)
    sample = dataset[0]
    assert isinstance(sample, InstanceSegmentationSample)
    assert sample.label is not None
    assert sample.masks is not None
    assert sample.label.tolist() == [1]
    assert sample.bboxes.tolist() == [[2, 2, 6, 6]]
    expected = torch.zeros(1, 16, 16, dtype=torch.uint8)
    expected[:, 2:7, 2:7] = 1
    assert torch.equal(sample.masks, expected)

    crop.make_params.return_value.update(width=24, height=28)
    reversed_pipeline = CPUAugmentationPipeline([crop, zoom, v2.SanitizeBoundingBoxes(), Resize((18, 20))])
    cropped = InstanceSegDataset(source, reversed_pipeline)[0]
    assert isinstance(cropped, InstanceSegmentationSample)
    assert cropped.masks is not None
    assert cropped.masks.any()
    assert not cropped.masks[:, :, :4].any()


@pytest.mark.parametrize(
    ("fill", "mode", "resize_kwargs"),
    [
        (0, "deferred", {}),
        (1, "deferred", {}),
        (0, "normalize", {}),
        (0, "intensity_after_zoom", {}),
        (0, "deferred", {"antialias": False}),
        (0, "deferred", {"interpolation": v2.InterpolationMode.BICUBIC}),
    ],
)
def test_polygon_zoom_matches_dense_rgb_resize(fill: int, mode: str, resize_kwargs: dict) -> None:
    normalize = mode == "normalize"
    image = torch.arange(3 * 150 * 80).reshape(3, 150, 80).remainder(251).float() / 250
    sample = InstanceSegmentationPolygonSample(
        image=tv_tensors.Image(image),
        bboxes=torch.tensor([[4, 90, 20, 140]]),
        polygons=np.array([[[4, 90], [20, 90], [20, 140], [4, 140]]], dtype=np.float32),
        label=torch.tensor([0]),
        dm_image_info=DmImageInfo(width=80, height=150),
        subset=Subset.TRAINING,
    )
    zoom = v2.RandomZoomOut(p=1.0, fill=fill)
    padding = [20, 11, 60, 139]
    zoom.make_params = Mock(return_value={"padding": padding})
    crop = RandomIoUCrop()
    crop.make_params = Mock(
        return_value={"left": 21, "top": 5, "width": 105, "height": 190, "is_within_crop_area": torch.tensor([True])},
    )

    def check_canvas(module, args, output) -> None:
        if fill == 0 and mode == "deferred":
            assert output["image"].untyped_storage().nbytes() == 0
        else:
            assert output["image"].shape[0] == 3

    zoom.register_forward_hook(check_canvas)
    expected = v2.functional.pad(image, padding, fill=fill)
    transforms: list[torch.nn.Module] = [zoom]
    if normalize:
        normalization = v2.Normalize(mean=[0.1] * 3, std=[0.8] * 3)
        transforms.append(normalization)
        expected = normalization(expected)
    else:
        if mode == "intensity_after_zoom":
            transforms.append(_IntensityAdapter(torch.nn.Identity()))
        transforms.extend([crop, v2.SanitizeBoundingBoxes()])
        expected = v2.functional.crop(expected, 5, 21, 190, 105)
    result = CPUAugmentationPipeline([*transforms, Resize((48, 32), **resize_kwargs)])(sample)
    assert result is not None
    resized = v2.functional.resize(
        expected,
        [48, 32],
        interpolation=resize_kwargs.get("interpolation", v2.InterpolationMode.BILINEAR),
        antialias=resize_kwargs.get("antialias", True),
    )
    assert torch.equal(result.image, resized.clamp(0, 1))


def test_mask_resize_plan_keeps_masks_deferred_when_intensity_follows_zoom() -> None:
    zoom = v2.RandomZoomOut(fill=0)
    intensity = _IntensityAdapter(torch.nn.Identity())
    before = CPUAugmentationPipeline([intensity, zoom, RandomIoUCrop(), Resize((8, 8))]).mask_resize_plan
    after = CPUAugmentationPipeline([zoom, intensity, RandomIoUCrop(), Resize((8, 8))]).mask_resize_plan
    assert (before.defer_masks, before.defer_image) == (True, True)
    assert (after.defer_masks, after.defer_image) == (True, False)
    assert after.resize is not None


class TestInstanceSegDataset:
    def setup_method(self):
        # Mock Datumaro experimental Dataset subset
        self.mock_dm_subset = Mock(spec=Dataset)
        self.mock_dm_subset.__len__ = Mock(return_value=5)
        self.mock_dm_subset.convert_to_schema = Mock(return_value=self.mock_dm_subset)

        # Mock schema attributes for label_info
        mock_schema = Mock()
        mock_attributes = {"label": Mock()}
        mock_attributes["label"].categories = Mock()
        mock_attributes["label"].categories.labels = ["person", "car", "dog"]
        mock_schema.attributes = mock_attributes
        self.mock_dm_subset.schema = mock_schema

        # Mock label_categories used by the dataset implementation
        mock_label_categories = Mock()
        mock_label_categories.labels = ["person", "car", "dog"]
        self.mock_dm_subset.label_categories = mock_label_categories

        self.mock_transforms = Mock()

    def test_get_idx_list_per_classes_int_and_string(self):
        # Prepare items with multi-instance labels per sample
        mock_items = []
        for lbls in ([0, 1], [2], [1, 2], [0]):
            mock_item = Mock()
            mock_item.label.tolist.return_value = list(lbls)
            mock_items.append(mock_item)

        self.mock_dm_subset.__getitem__ = Mock(side_effect=mock_items)

        dataset = InstanceSegDataset(
            dm_subset=self.mock_dm_subset,
            transforms=self.mock_transforms,
        )

        dataset.dm_subset.__len__ = Mock(return_value=4)

        # Integer mapping
        result_int = dataset.get_idx_list_per_classes()
        assert result_int == {0: [0, 3], 1: [0, 2], 2: [1, 2]}

        # String mapping
        # Reset side_effect for second pass
        self.mock_dm_subset.__getitem__.side_effect = mock_items
        result_str = dataset.get_idx_list_per_classes(use_string_label=True)
        assert result_str == {
            "person": [0, 3],
            "car": [0, 2],
            "dog": [1, 2],
        }


class TestInstanceSegDatasetLabelRange:
    """Test that instance segmentation labels are not limited to the UInt8 range."""

    def test_label_field_is_uint16(self) -> None:
        assert InstanceSegmentationSample.label.dtype == pl.UInt16()  # type: ignore[attr-defined]

    def test_labels_above_255(self) -> None:
        num_classes = 300
        labels = [[0, 255], [256, num_classes - 1], []]
        categories = {
            "label": LabelCategories(labels=tuple(f"class_{i}" for i in range(num_classes))),
            "masks": MaskCategories(
                labels=["background", "instance"],
                colormap=Colormap({0: RgbColor(0, 0, 0), 1: RgbColor(255, 255, 255)}),
            ),
        }
        dm_dataset = Dataset(InstanceSegmentationSample, categories=categories)  # type: ignore[arg-type]
        for sample_labels in labels:
            n = len(sample_labels)
            masks = torch.zeros(n, 8, 8, dtype=torch.uint8)
            masks[:, :4, :4] = 1
            dm_dataset.append(
                InstanceSegmentationSample(
                    image=tv_tensors.Image(torch.zeros(3, 8, 8, dtype=torch.uint8)),
                    label=torch.tensor(sample_labels, dtype=torch.uint16),
                    bboxes=torch.tensor([[0.0, 0.0, 4.0, 4.0]] * n).reshape(-1, 4),
                    masks=tv_tensors.Mask(masks),
                    dm_image_info=DmImageInfo(width=8, height=8),
                    subset=Subset.TRAINING,
                ),
            )
        dataset = InstanceSegDataset(dm_subset=dm_dataset, transforms=[])
        batch = _default_collate_fn([dataset[i] for i in range(len(labels))])
        assert batch.labels is not None
        assert all(label.dtype == torch.long for label in batch.labels)
        assert [label.tolist() for label in batch.labels] == labels
        assert dataset.get_idx_list_per_classes() == {0: [0], 255: [0], 256: [1], num_classes - 1: [1]}
