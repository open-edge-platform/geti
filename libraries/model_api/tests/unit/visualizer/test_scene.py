"""Tests for scene."""

# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from model_api.models.result import (
    AnomalyResult,
    ClassificationResult,
    DetectionResult,
    ImageResultWithSoftPrediction,
    InstanceSegmentationResult,
)
from model_api.models.result.classification import Label
from model_api.visualizer import Visualizer


def test_anomaly_scene(mock_image: Image, tmpdir: Path):
    """Test if the anomaly scene is created."""
    heatmap = np.ones(mock_image.size, dtype=np.uint8)
    heatmap *= 255

    mask = np.zeros(mock_image.size, dtype=np.uint8)
    mask[32:96, 32:96] = 255
    mask[40:80, 0:128] = 255

    anomaly_result = AnomalyResult(
        anomaly_map=heatmap,
        pred_boxes=np.array([[0, 0, 128, 128], [32, 32, 96, 96]]),
        pred_label="Anomaly",
        pred_mask=mask,
        pred_score=0.85,
    )

    visualizer = Visualizer()
    visualizer.save(mock_image, anomaly_result, tmpdir / "anomaly_scene.jpg")
    assert Path(tmpdir / "anomaly_scene.jpg").exists()


def test_anomaly_scene_none_anomaly_map(mock_image: Image):
    """Test AnomalyScene when anomaly_map is None (returns [])."""
    anomaly_result = AnomalyResult(
        anomaly_map=None,
        pred_boxes=np.array([[0, 0, 50, 50]]),
        pred_label="Anomaly",
        pred_mask=np.zeros(mock_image.size, dtype=np.uint8),
        pred_score=0.85,
    )
    visualizer = Visualizer()
    rendered = visualizer.render(mock_image, anomaly_result)
    assert isinstance(rendered, Image.Image)


def test_anomaly_scene_none_pred_boxes(mock_image: Image):
    """Test AnomalyScene when pred_boxes is None (returns [])."""
    heatmap = np.ones(mock_image.size, dtype=np.uint8) * 255
    anomaly_result = AnomalyResult(
        anomaly_map=heatmap,
        pred_boxes=None,
        pred_label="Anomaly",
        pred_mask=np.zeros(mock_image.size, dtype=np.uint8),
        pred_score=0.85,
    )
    visualizer = Visualizer()
    rendered = visualizer.render(mock_image, anomaly_result)
    assert isinstance(rendered, Image.Image)


def test_anomaly_scene_none_pred_mask(mock_image: Image):
    """Test AnomalyScene when pred_mask is None (returns [])."""
    heatmap = np.ones(mock_image.size, dtype=np.uint8) * 255
    anomaly_result = AnomalyResult(
        anomaly_map=heatmap,
        pred_boxes=np.array([[0, 0, 50, 50]]),
        pred_label="Anomaly",
        pred_mask=None,
        pred_score=0.85,
    )
    visualizer = Visualizer()
    rendered = visualizer.render(mock_image, anomaly_result)
    assert isinstance(rendered, Image.Image)


def test_classification_scene(mock_image: Image, tmpdir: Path):
    """Test if the classification scene is created."""
    classification_result = ClassificationResult(
        top_labels=[
            Label(name="cat", confidence=0.95),
            Label(name="dog", confidence=0.90),
        ],
        saliency_map=np.ones(mock_image.size, dtype=np.uint8),
    )
    visualizer = Visualizer()
    visualizer.save(
        mock_image,
        classification_result,
        tmpdir / "classification_scene.jpg",
    )
    assert Path(tmpdir / "classification_scene.jpg").exists()


def test_detection_scene(mock_image: Image, tmpdir: Path):
    """Test if the detection scene is created."""
    detection_result = DetectionResult(
        bboxes=np.array([[0, 0, 128, 128], [32, 32, 96, 96]]),
        labels=np.array([0, 1]),
        label_names=["person", "car"],
        scores=np.array([0.85, 0.75]),
        saliency_map=(np.ones((1, 2, 6, 8)) * 255).astype(np.uint8),
    )
    visualizer = Visualizer()
    visualizer.save(mock_image, detection_result, tmpdir / "detection_scene.jpg")
    assert Path(tmpdir / "detection_scene.jpg").exists()


@pytest.mark.parametrize("with_saliency_map", [True, False])
def test_segmentation_scene(mock_image: Image, tmpdir: Path, with_saliency_map: bool):
    """Test if the segmentation scene is created."""
    visualizer = Visualizer()

    instance_segmentation_result = InstanceSegmentationResult(
        bboxes=np.array([[0, 0, 128, 128], [32, 32, 96, 96]]),
        labels=np.array([0, 1]),
        masks=np.array(
            [
                np.ones((128, 128), dtype=np.uint8),
            ],
        ),
        scores=np.array([0.85, 0.75]),
        label_names=["person", "car"],
        saliency_map=[np.ones((128, 128), dtype=np.uint8) * 255] if with_saliency_map else None,
        feature_vector=np.array([1, 2, 3, 4]),
    )

    visualizer.save(
        mock_image,
        instance_segmentation_result,
        tmpdir / "instance_segmentation_scene.jpg",
    )
    assert Path(tmpdir / "instance_segmentation_scene.jpg").exists()

    # Test ImageResultWithSoftPrediction
    soft_prediction_result = ImageResultWithSoftPrediction(
        resultImage=np.array(
            [[0, 1, 2], [1, 2, 0], [2, 0, 1]],
            dtype=np.uint8,
        ),  # 3x3 test image with 3 classes
        soft_prediction=np.ones(
            (3, 3, 3),
            dtype=np.float32,
        ),  # 3 classes, 3x3 prediction
        saliency_map=np.ones((3, 3), dtype=np.uint8) * 255 if with_saliency_map else None,
        feature_vector=np.array([1, 2, 3, 4]),
    )

    visualizer.save(
        mock_image,
        soft_prediction_result,
        tmpdir / "soft_prediction_scene.jpg",
    )
    assert Path(tmpdir / "soft_prediction_scene.jpg").exists()


def test_instance_segmentation_bounding_boxes(mock_image: Image):
    """Test InstanceSegmentationScene._get_bounding_boxes() with actual data."""
    from model_api.visualizer.scene.segmentation.instance_segmentation import InstanceSegmentationScene

    result = InstanceSegmentationResult(
        bboxes=np.array([[10, 20, 80, 90], [30, 30, 60, 60]]),
        labels=np.array([0, 1]),
        masks=np.array([
            np.ones((100, 100), dtype=np.uint8),
            np.ones((100, 100), dtype=np.uint8),
        ]),
        scores=np.array([0.85, 0.75]),
        label_names=["person", "car"],
        saliency_map=None,
        feature_vector=np.array([1, 2, 3]),
    )

    scene = InstanceSegmentationScene(mock_image, result)
    bboxes = scene._get_bounding_boxes(result)  # noqa: SLF001
    assert len(bboxes) == 2
    assert bboxes[0].label == "person (0.85)"
    assert bboxes[1].label == "car (0.75)"


def test_instance_segmentation_polygons_from_crops_match_dense_masks(mock_image: Image):
    """Crops give the same polygons as dense masks and never build the dense (N, H, W) array."""
    from model_api.visualizer.scene.segmentation.instance_segmentation import InstanceSegmentationScene

    crops = [(np.ones((20, 30), dtype=np.uint8), 40, 50), (np.ones((10, 10), dtype=np.uint8), 5, 6)]
    common = {
        "bboxes": np.array([[40, 50, 70, 70], [5, 6, 15, 16]]),
        "labels": np.array([0, 1]),
        "scores": np.array([0.85, 0.75]),
        "label_names": ["person", "car"],
        "saliency_map": None,
        "feature_vector": np.array([1, 2, 3]),
    }
    tiled = InstanceSegmentationResult(masks=None, mask_crops=crops, image_shape=(128, 128), **common)
    dense = InstanceSegmentationResult(masks=tiled.masks.copy(), **common)
    tiled = InstanceSegmentationResult(masks=None, mask_crops=crops, image_shape=(128, 128), **common)

    tiled_polygons = InstanceSegmentationScene(mock_image, tiled).polygon
    dense_polygons = InstanceSegmentationScene(mock_image, dense).polygon

    assert tiled_polygons is not None
    assert dense_polygons is not None
    assert [p.points for p in tiled_polygons] == [p.points for p in dense_polygons]
    assert len(tiled_polygons[0].points) > 2
    assert tiled._masks is None  # noqa: SLF001


def test_instance_segmentation_polygons_follow_replaced_masks(mock_image: Image):
    """After `result.masks` is replaced, rendering uses the new masks, not the crops the result was built from."""
    from model_api.visualizer.scene.segmentation.instance_segmentation import InstanceSegmentationScene

    common = {
        "bboxes": np.array([[40, 50, 70, 70]]),
        "labels": np.array([0]),
        "scores": np.array([0.85]),
        "label_names": ["person"],
        "saliency_map": None,
        "feature_vector": np.array([1, 2, 3]),
    }
    crops = [(np.ones((20, 30), dtype=np.uint8), 40, 50)]
    result = InstanceSegmentationResult(masks=None, mask_crops=crops, image_shape=(128, 128), **common)
    new_masks = np.zeros((1, 128, 128), dtype=np.uint8)
    new_masks[0, 10:40, 20:50] = 1
    result.masks = new_masks

    polygons = InstanceSegmentationScene(mock_image, result).polygon
    expected = InstanceSegmentationScene(mock_image, InstanceSegmentationResult(masks=new_masks, **common)).polygon

    assert polygons is not None
    assert expected is not None
    assert [p.points for p in polygons] == [p.points for p in expected]
