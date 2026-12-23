# Copyright (C) 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from uuid import uuid4

import cv2
import model_api.models.result
import numpy as np
import pytest
from model_api.models import ClassificationResult, DetectionResult, InstanceSegmentationResult
from shapely.geometry import Polygon as ShapelyPolygon

from app.models import DatasetItemAnnotation, FullImage, Label, LabelReference, Point, Polygon, Rectangle
from app.services.data_collect.prediction_converter import convert_prediction, get_confidence_scores


@pytest.mark.parametrize("strict", [False, True])
def test_convert_prediction_empty_classification(strict: bool) -> None:
    assert convert_prediction(labels=[], prediction=ClassificationResult(top_labels=[]), strict=strict) == []


@pytest.mark.parametrize(
    "prediction",
    [
        ClassificationResult(
            top_labels=[
                model_api.models.result.Label(id=0, name="cat", confidence=0.9),
                model_api.models.result.Label(id=99, name="unknown", confidence=0.8),
            ]
        ),
        DetectionResult(
            bboxes=np.array([[1, 1, 10, 10], [2, 2, 12, 12]]),
            labels=np.array([0, 99]),
            scores=np.array([0.9, 0.8]),
            label_names=["cat", "unknown"],
        ),
        InstanceSegmentationResult(
            bboxes=np.array([[0, 0, 19, 19], [0, 0, 19, 19]]),
            labels=np.array([0, 99]),
            masks=np.ones((2, 20, 20), dtype=np.uint8),
            scores=np.array([0.9, 0.8]),
            label_names=["cat", "unknown"],
        ),
    ],
)
def test_convert_prediction_strict_rejects_partially_unmatched_labels(prediction) -> None:
    labels = [Label(id=uuid4(), project_id=uuid4(), name="cat", color="#ff0000", hotkey="")]

    with pytest.raises(ValueError, match="cannot be resolved"):
        convert_prediction(labels=labels, prediction=prediction, strict=True)

    assert len(convert_prediction(labels=labels, prediction=prediction)) == 1


def test_convert_prediction_trained_labels_resolve_renamed_and_reject_deleted_labels() -> None:
    cat = Label(id=uuid4(), project_id=uuid4(), name="cat", color="#ff0000", hotkey="")
    dog = Label(id=uuid4(), project_id=cat.project_id, name="dog", color="#00ff00", hotkey="")

    def detection(label_name: str) -> DetectionResult:
        return DetectionResult(
            bboxes=np.array([[1, 1, 10, 10]]),
            labels=np.array([0]),
            scores=np.array([0.9]),
            label_names=[label_name],
        )

    # The model was trained when "dog" was still called "old name", and with another "cat" that was deleted since.
    trained_labels = {"old name": dog, "cat": None}
    renamed = convert_prediction(
        labels=[cat, dog], prediction=detection("old_name"), strict=True, trained_labels=trained_labels
    )
    assert renamed[0].labels == [LabelReference(id=dog.id)]

    # The project label that is called "cat" today is not the one the model was trained with.
    with pytest.raises(ValueError, match="cannot be resolved"):
        convert_prediction(labels=[cat, dog], prediction=detection("cat"), strict=True, trained_labels=trained_labels)


def test_convert_prediction_strict_never_guesses_from_class_index() -> None:
    """Class indices are model specific (instance segmentation models report them one-based), so they may only
    back a prediction that a user still has to review, never an annotation that is accepted as is."""
    cat = Label(id=uuid4(), project_id=uuid4(), name="cat", color="#ff0000", hotkey="")
    dog = Label(id=uuid4(), project_id=cat.project_id, name="dog", color="#00ff00", hotkey="")
    prediction = InstanceSegmentationResult(
        bboxes=np.array([[0, 0, 19, 19]]),
        labels=np.array([1]),
        masks=np.ones((1, 20, 20), dtype=np.uint8),
        scores=np.array([0.9]),
        label_names=["unknown"],
    )

    with pytest.raises(ValueError, match="cannot be resolved"):
        convert_prediction(labels=[cat, dog], prediction=prediction, strict=True)

    assert convert_prediction(labels=[cat, dog], prediction=prediction)[0].labels == [LabelReference(id=dog.id)]


def test_convert_prediction_detection_underscore_label_names() -> None:
    """Labels with spaces should match model predictions where spaces are underscores.

    Model API embeds label names in a space-separated rt_info field, so
    spaces within a label name are replaced with underscores during export.
    The prediction converter must normalise the name before matching.
    """
    project_id = uuid4()
    labels = [
        Label(id=uuid4(), project_id=project_id, name="Cabernet Franc", color="#ff0000", hotkey=""),
        Label(id=uuid4(), project_id=project_id, name="Sauvignon Blanc", color="#00ff00", hotkey=""),
    ]
    coords = [[10, 20, 50, 60], [70, 80, 130, 150]]
    raw_prediction = DetectionResult(
        bboxes=np.array(coords),
        labels=np.array([0, 1]),
        scores=np.array([0.91, 0.85]),
        label_names=["Cabernet_Franc", "Sauvignon_Blanc"],  # underscores from model
    )

    annotations = convert_prediction(labels=labels, prediction=raw_prediction)

    assert len(annotations) == 2
    assert annotations[0].labels == [LabelReference(id=labels[0].id)]
    assert annotations[0].confidences == [0.91]
    assert annotations[1].labels == [LabelReference(id=labels[1].id)]
    assert annotations[1].confidences == [0.85]


def test_get_confidence_scores_classification() -> None:
    # Arrange
    raw_prediction = ClassificationResult(
        top_labels=[
            model_api.models.result.Label(id=1, name="cat", confidence=0.81),
            model_api.models.result.Label(id=2, name="dog", confidence=0.63),
        ],
        raw_scores=np.array([0.19, 0.81]),
        saliency_map=None,
        feature_vector=None,
    )

    # Act
    confidence_scores = get_confidence_scores(prediction=raw_prediction)

    # Assert
    assert confidence_scores == [0.81, 0.63]


def test_get_confidence_scores_detection() -> None:
    # Arrange
    raw_prediction = DetectionResult(
        bboxes=np.array([]),
        labels=np.array([1, 2]),
        scores=np.array([0.86, 0.62]),
        label_names=["cat", "dog"],
        saliency_map=None,
        feature_vector=None,
    )

    # Act
    confidence_scores = get_confidence_scores(prediction=raw_prediction)

    # Assert
    assert confidence_scores == [0.86, 0.62]


def test_get_confidence_scores_segmentation() -> None:
    # Arrange

    raw_prediction = InstanceSegmentationResult(
        bboxes=np.array([]),
        labels=np.array([1, 2]),
        masks=np.array([]),
        scores=np.array([0.32, 0.58]),
        label_names=["cat", "dog"],
        saliency_map=None,
        feature_vector=None,
    )

    # Act
    confidence_scores = get_confidence_scores(prediction=raw_prediction)

    # Assert
    assert confidence_scores == [0.32, 0.58]


@pytest.mark.parametrize(
    "label_names, predicted_label_names",
    [
        (["cat", "dog"], ["cat", "dog"]),
        (["black cat", "white dog"], ["black_cat", "white_dog"]),
        (["black cat", "white dog"], ["cat", "dog"]),
    ],
)
def test_convert_prediction_classification(label_names: list[str], predicted_label_names: list[str]) -> None:
    # Arrange
    project_id, label_1_id, label_2_id = uuid4(), uuid4(), uuid4()
    labels = [
        Label(id=label_1_id, project_id=project_id, name=label_names[0], color="#00ff00", hotkey="d"),
        Label(id=label_2_id, project_id=project_id, name=label_names[1], color="#ff0000", hotkey="c"),
    ]
    raw_prediction = ClassificationResult(  # multilabel sample with two labels
        top_labels=[
            model_api.models.result.Label(id=0, name=predicted_label_names[0], confidence=0.81),
            model_api.models.result.Label(id=1, name=predicted_label_names[1], confidence=0.65),
        ],
    )

    # Act
    annotations = convert_prediction(labels=labels, prediction=raw_prediction)

    # Assert
    assert annotations == [
        DatasetItemAnnotation(
            shape=FullImage(),
            labels=[LabelReference(id=labels[0].id), LabelReference(id=labels[1].id)],
            confidences=[0.81, 0.65],
        )
    ]


@pytest.mark.parametrize(
    "label_names, predicted_label_names",
    [
        (["cat", "dog"], ["cat", "dog"]),
        (["black cat", "white dog"], ["black_cat", "white_dog"]),
        (["black cat", "white dog"], ["cat", "dog"]),
    ],
)
def test_convert_prediction_detection(label_names: list[str], predicted_label_names: list[str]) -> None:
    # Arrange
    project_id, label_1_id, label_2_id = uuid4(), uuid4(), uuid4()
    labels = [
        Label(id=label_1_id, project_id=project_id, name=label_names[0], color="#ff0000", hotkey="c"),
        Label(id=label_2_id, project_id=project_id, name=label_names[1], color="#00ff00", hotkey="d"),
    ]
    coords = [[12, 41, 30, 65], [130, 213, 164, 244]]  # bboxes in xyxy format
    raw_prediction = DetectionResult(
        bboxes=np.array(coords),
        labels=np.array([1, 0]),
        scores=np.array([0.81, 0.84]),
        label_names=[predicted_label_names[1], predicted_label_names[0]],
    )

    # Act
    annotations = convert_prediction(labels=labels, prediction=raw_prediction)

    # Assert
    assert annotations == [
        DatasetItemAnnotation(
            shape=Rectangle(x=12, y=41, width=18, height=24),
            labels=[LabelReference(id=labels[1].id)],
            confidences=[0.81],
        ),
        DatasetItemAnnotation(
            shape=Rectangle(x=130, y=213, width=34, height=31),
            labels=[LabelReference(id=labels[0].id)],
            confidences=[0.84],
        ),
    ]


@pytest.mark.parametrize(
    "label_names, predicted_label_names",
    [
        (["cat", "dog"], ["cat", "dog"]),
        (["black cat", "white dog"], ["black_cat", "white_dog"]),
        (["black cat", "white dog"], ["cat", "dog"]),
    ],
)
def test_convert_prediction_segmentation(label_names: list[str], predicted_label_names: list[str]) -> None:
    # Arrange
    # First mask - rectangle in the left portion
    mask1 = np.zeros((100, 200), dtype=np.uint8)
    cv2.rectangle(mask1, (10, 20), (50, 70), 255, -1)

    # Second mask - rectangle in the right portion
    mask2 = np.zeros((100, 200), dtype=np.uint8)
    cv2.rectangle(mask2, (120, 30), (180, 80), 255, -1)

    label_cat = Label(id=uuid4(), project_id=uuid4(), name=label_names[0], color="#ff0000", hotkey="c")
    label_dog = Label(id=uuid4(), project_id=uuid4(), name=label_names[1], color="#00ff00", hotkey="d")

    # Bounding boxes corresponding to the masks (xyxy format)
    coords = [[10, 20, 50, 70], [120, 30, 180, 80]]
    raw_prediction = InstanceSegmentationResult(
        bboxes=np.array(coords),
        labels=np.array([0, 1]),
        masks=np.array([mask1, mask2]),
        scores=np.array([0.81, 0.92]),
        label_names=[predicted_label_names[0], predicted_label_names[1]],
    )

    # Act
    annotations = convert_prediction(labels=[label_cat, label_dog], prediction=raw_prediction)

    # Assert
    assert annotations == [
        DatasetItemAnnotation(
            shape=Polygon(points=[Point(x=10, y=20), Point(x=10, y=70), Point(x=50, y=70), Point(x=50, y=20)]),
            labels=[LabelReference(id=label_cat.id)],
            confidences=[0.81],
        ),
        DatasetItemAnnotation(
            shape=Polygon(points=[Point(x=120, y=30), Point(x=120, y=80), Point(x=180, y=80), Point(x=180, y=30)]),
            labels=[LabelReference(id=label_dog.id)],
            confidences=[0.92],
        ),
    ]


def _diagonal_touch_mask() -> np.ndarray:
    mask = np.zeros((20, 20), dtype=np.uint8)
    mask[2:8, 2:8] = 1
    mask[8:16, 8:16] = 1
    return mask


def _single_pixel_bridge_mask() -> np.ndarray:
    mask = np.zeros((20, 20), dtype=np.uint8)
    mask[2:8, 2:8] = 1
    mask[5, 8:12] = 1
    mask[2:8, 12:16] = 1
    return mask


def _large_bridge_mask() -> np.ndarray:
    # Large enough that the approximation epsilon exceeds the 1 px repair simplification cap.
    mask = np.zeros((1200, 1200), dtype=np.uint8)
    mask[100:500, 100:500] = 1
    mask[300, 500:900] = 1
    mask[100:500, 900:1100] = 1
    return mask


def _border_diagonal_touch_mask() -> np.ndarray:
    mask = np.zeros((20, 20), dtype=np.uint8)
    mask[0:8, 0:8] = 1
    mask[8:16, 8:16] = 1
    return mask


def _convert_single_mask(mask: np.ndarray) -> list[DatasetItemAnnotation]:
    label = Label(id=uuid4(), project_id=uuid4(), name="cat", color="#ff0000", hotkey="c")
    ys, xs = np.nonzero(mask)
    prediction = InstanceSegmentationResult(
        bboxes=np.array([[xs.min(), ys.min(), xs.max(), ys.max()]]),
        labels=np.array([0]),
        masks=np.array([mask]),
        scores=np.array([0.9]),
        label_names=[label.name],
    )
    return convert_prediction(labels=[label], prediction=prediction)


@pytest.mark.parametrize(
    "mask_factory",
    [_diagonal_touch_mask, _single_pixel_bridge_mask, _large_bridge_mask, _border_diagonal_touch_mask],
)
def test_convert_prediction_preserves_thin_connections(mask_factory: Callable[[], np.ndarray]) -> None:
    # Arrange
    mask = mask_factory()

    # Act
    (annotation,) = _convert_single_mask(mask)

    # Assert: valid polygon, inside the image, that still covers the whole mask
    assert annotation.confidences == [0.9]
    assert isinstance(annotation.shape, Polygon)
    points = [(point.x, point.y) for point in annotation.shape.points]
    polygon = ShapelyPolygon(points)
    assert polygon.is_valid
    min_x, min_y, max_x, max_y = polygon.bounds
    assert min_x >= 0 and min_y >= 0 and max_x <= mask.shape[1] - 1 and max_y <= mask.shape[0] - 1
    restored = np.zeros_like(mask)
    cv2.fillPoly(restored, [np.rint(points).astype(np.int32)], 1)
    # The large mask is simplified by up to 1 px along its border, the small ones must match exactly.
    min_coverage = 0.99 if mask.shape[0] > 20 else 1.0
    assert restored[mask == 1].mean() >= min_coverage


def test_convert_prediction_keeps_valid_contour_when_approximation_collapses() -> None:
    # Arrange: a thin strip whose Douglas-Peucker approximation has fewer than 3 points
    mask = np.zeros((1200, 1200), dtype=np.uint8)
    mask[10:12, 5:1100] = 1
    raw_contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)

    # Act
    (annotation,) = _convert_single_mask(mask)

    # Assert: the valid raw contour is returned unchanged
    assert isinstance(annotation.shape, Polygon)
    assert [(point.x, point.y) for point in annotation.shape.points] == [tuple(p) for p in raw_contours[0][:, 0]]


def test_convert_prediction_segmentation_reduces_polygon_points() -> None:
    # Arrange: a large filled circle produces a contour with many points before simplification.
    mask = np.zeros((400, 400), dtype=np.uint8)
    cv2.circle(mask, (200, 200), 150, 255, -1)

    raw_contours, hierarchies = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    assert hierarchies is not None
    # Mirror the converter's filtering: only external contours (parent index == -1) are used.
    external_point_counts = [
        len(contour) for contour, hierarchy in zip(raw_contours, hierarchies[0], strict=True) if hierarchy[3] == -1
    ]
    raw_point_count = max(external_point_counts)

    label = Label(id=uuid4(), project_id=uuid4(), name="cat", color="#ff0000", hotkey="c")
    raw_prediction = InstanceSegmentationResult(
        bboxes=np.array([[50, 50, 350, 350]]),
        labels=np.array([0]),
        masks=np.array([mask]),
        scores=np.array([0.9]),
        label_names=["cat"],
    )

    # Act
    annotations = convert_prediction(labels=[label], prediction=raw_prediction)

    # Assert
    assert len(annotations) == 1
    polygon = annotations[0].shape
    assert isinstance(polygon, Polygon)
    assert 3 <= len(polygon.points) < raw_point_count


def test_convert_prediction_segmentation_uses_mask_crops_at_their_offset() -> None:
    """Tiled output keeps crops with an offset; the polygon must land in full-image coordinates."""
    label = Label(id=uuid4(), project_id=uuid4(), name="cat", color="#ff0000", hotkey="c")
    crop = np.ones((20, 30), dtype=np.uint8)
    prediction = InstanceSegmentationResult(
        bboxes=np.array([[100, 50, 130, 70]]),
        labels=np.array([0]),
        masks=None,
        scores=np.array([0.9]),
        label_names=["cat"],
        mask_crops=[(crop, 100, 50)],
        image_shape=(1000, 2000),
    )

    annotations = convert_prediction(labels=[label], prediction=prediction)

    assert len(annotations) == 1
    polygon = annotations[0].shape
    assert isinstance(polygon, Polygon)
    xs = [point.x for point in polygon.points]
    ys = [point.y for point in polygon.points]
    assert (min(xs), min(ys), max(xs), max(ys)) == (100, 50, 129, 69)
    # The dense (N, H, W) masks must not be built just to read one crop.
    assert prediction._masks is None
