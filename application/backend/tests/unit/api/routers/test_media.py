# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import ANY, MagicMock, PropertyMock, call, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import status
from PIL import Image as PILImage

from app.api.dependencies import (
    get_dataset_service,
    get_dataset_view_service,
    get_inference_media_limit,
    get_media_prediction_service,
    get_media_segment_service,
    get_ome_rendering_service,
    get_project_service,
    get_upload_max_size,
)
from app.api.schemas.media import (
    ImageView,
    MediaAnnotationStatusView,
    MediaViewAdapter,
    SetMediaAnnotations,
    VideoAnnotationStatusView,
    VideoFrameView,
    VideoView,
)
from app.models import (
    BatchInferenceMedia,
    BatchInferencePrediction,
    BatchInferenceResult,
    DatasetItem,
    DatasetItemAnnotation,
    DatasetItemAnnotationStatus,
    DatasetItemSubset,
    Image,
    LabelReference,
    MediaStorage,
    MediaType,
    Rectangle,
    Video,
    VideoFrame,
)
from app.models.media import (
    ImageFormat,
    IndexRange,
    MediaAnnotationStatistics,
    MediaAnnotationStatus,
    MediaListPredictionRequest,
    MediaPredictionRequest,
    MediaSortBy,
    OmeImage,
    OmePlane,
    PlaneRange,
    SortDirection,
    VideoAnnotationStatus,
    VideoFormat,
    VideoRange,
)
from app.models.system import DeviceInfo, DeviceType
from app.services import (
    DatasetService,
    DatasetViewService,
    MediaPredictionService,
    ProjectService,
    ResourceNotFoundError,
    ResourceType,
)
from app.services.dataset_service import AnnotationValidationError, SubsetAlreadyAssignedError
from app.services.inference import InferenceBusyError
from app.services.media_numpy_loader import BinaryNotFoundError
from app.services.media_prediction_service import VideoRangeError
from app.services.media_service import ImageMetadata, InvalidImageError, MediaFilters
from app.services.ome.ingest import OmeMediaTooLargeError
from app.services.sam import MediaSegmentService


@pytest.fixture
def fxt_image_media():
    return Image(
        id=uuid4(),
        type=MediaType.IMAGE,
        project_id=uuid4(),
        name="test_image",
        format=ImageFormat.JPG,
        width=1024,
        height=768,
        size=2048,
        source_id=uuid4(),
    )


@pytest.fixture
def fxt_video_media():
    return Video(
        id=uuid4(),
        type=MediaType.VIDEO,
        project_id=uuid4(),
        name="test_video",
        format=VideoFormat.MP4,
        width=1024,
        height=768,
        size=2048,
        fps=25,
        frame_count=1000,
        annotation_status=VideoAnnotationStatus(annotated_video_frames=100),
        source_id=uuid4(),
    )


@pytest.fixture
def fxt_ome_media():
    return OmeImage(
        id=uuid4(),
        type=MediaType.OME_IMAGE,
        project_id=uuid4(),
        name="specimen",
        format=ImageFormat.OME_TIFF,
        width=5,
        height=4,
        size=1024,
        source_id=None,
    )


@pytest.fixture
def fxt_ome_plane(fxt_ome_media):
    return OmePlane(
        id=uuid4(),
        project_id=fxt_ome_media.project_id,
        name="specimen_z12_t0",
        source_id=None,
        type=MediaType.OME_PLANE,
        format=ImageFormat.PNG,
        width=fxt_ome_media.width,
        height=fxt_ome_media.height,
        size=0,
        ome_image_id=fxt_ome_media.id,
        z_index=12,
        t_index=0,
    )


@pytest.mark.parametrize("query", ["z=0", "t=0", "z=0&t=0&frame_index=0"])
@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_ome_annotation_invalid_selectors(
    fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_ome_media, fxt_client, query, method
):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    response = fxt_client.request(
        method,
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations?{query}",
        **({"json": {"annotations": []}} if method == "post" else {}),
    )
    assert response.status_code == 400
    fxt_media_service.get_ome_plane.assert_not_called()
    fxt_dataset_service.register_ome_plane.assert_not_called()
    fxt_dataset_service.set_dataset_item_annotations.assert_not_called()


@pytest.mark.parametrize("query", ["z=-1&t=0", "z=13&t=0", "z=0&t=-1", "z=0&t=2"])
@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_ome_annotation_coordinate_errors(
    fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_ome_media, fxt_client, query, method
):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    fxt_media_service.get_ome_plane.side_effect = ValueError("OME z or t selection is out of range.")
    response = fxt_client.request(
        method,
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations?{query}",
        **({"json": {"annotations": []}} if method == "post" else {}),
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "OME z or t selection is out of range."
    fxt_dataset_service.register_ome_plane.assert_not_called()


@pytest.mark.parametrize("method", ["get", "post", "delete"])
def test_ome_annotations_require_coordinates(
    fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_ome_media, fxt_client, method
):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    response = fxt_client.request(
        method,
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations",
        **({"json": {"annotations": []}} if method == "post" else {}),
    )
    assert response.status_code == 400
    fxt_dataset_service.register_ome_plane.assert_not_called()


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("by_plane_id", [False, True])
def test_set_ome_plane_annotations(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_ome_media,
    fxt_ome_plane,
    fxt_client,
    registered,
    by_plane_id,
):
    requested_media = fxt_ome_plane if by_plane_id else fxt_ome_media
    fxt_media_service.get_media_by_id.return_value = requested_media
    fxt_media_service.get_ome_plane.return_value = fxt_ome_plane if registered else None
    fxt_dataset_service.register_ome_plane.return_value = fxt_ome_plane
    item = MagicMock(
        spec=DatasetItem,
        annotation_data=[],
        user_reviewed=True,
        prediction_model_id=None,
        subset=DatasetItemSubset.UNASSIGNED,
    )
    fxt_dataset_service.set_dataset_item_annotations.return_value = item
    fxt_dataset_service.assign_dataset_item_subset.return_value = item
    response = fxt_client.post(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{requested_media.id}/annotations",
        params={} if by_plane_id else {"z": 12, "t": 0},
        json={"annotations": [], "subset": "training"},
    )
    assert response.status_code == 201
    assert response.json()["media_id"] == str(fxt_ome_plane.id)
    if registered or by_plane_id:
        fxt_dataset_service.register_ome_plane.assert_not_called()
    else:
        assert fxt_dataset_service.method_calls == [
            call.register_ome_plane(fxt_get_project.id, fxt_ome_media.id, z=12, t=0),
            call.set_dataset_item_annotations(
                project=fxt_get_project,
                dataset_item_id=fxt_ome_plane.id,
                annotations=[],
                user_reviewed=True,
                prediction_model_id=None,
            ),
            call.assign_dataset_item_subset(
                project_id=fxt_get_project.id,
                dataset_item_id=fxt_ome_plane.id,
                subset=DatasetItemSubset.TRAINING,
            ),
        ]
    fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
        project=fxt_get_project,
        dataset_item_id=fxt_ome_plane.id,
        annotations=[],
        user_reviewed=True,
        prediction_model_id=None,
    )


@pytest.mark.parametrize("method", ["get", "delete"])
def test_unregistered_ome_plane_annotations_not_found(
    fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_ome_media, fxt_client, method
):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    fxt_media_service.get_ome_plane.return_value = None
    response = fxt_client.request(
        method, f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations?z=12&t=0"
    )
    assert response.status_code == 404
    fxt_dataset_service.register_ome_plane.assert_not_called()
    fxt_dataset_service.get_dataset_item_by_id.assert_not_called()
    fxt_dataset_service.delete_dataset_item_annotations.assert_not_called()


@pytest.mark.parametrize("by_plane_id", [False, True])
def test_ome_plane_thumbnail_and_binary_routing(
    fxt_app,
    fxt_get_project,
    fxt_project_service,
    fxt_media_service,
    fxt_ome_media,
    fxt_ome_plane,
    fxt_client,
    tmp_path,
    by_plane_id,
):
    rendering = MagicMock()
    selection = MagicMock(etag='"thumb-etag"')
    rendering.resolve_thumbnail.return_value = selection
    rendering.render_thumbnail_from_selection.return_value = b"thumbnail"
    fxt_app.dependency_overrides[get_ome_rendering_service] = lambda: rendering
    requested_media = fxt_ome_plane if by_plane_id else fxt_ome_media
    fxt_media_service.get_media_by_id.return_value = requested_media
    fxt_media_service.get_media_thumbnail_path_by_id.return_value = tmp_path / "not-materialized.jpg"
    fxt_media_service.get_ome_plane.return_value = None
    url = f"/api/projects/{fxt_get_project.id}/dataset/media/{requested_media.id}"
    params = {} if by_plane_id else {"z": 12, "t": 0}
    response = fxt_client.get(f"{url}/thumbnail", params=params)
    assert response.status_code == 200
    assert response.content == b"thumbnail"
    assert response.headers["etag"] == '"thumb-etag"'
    assert response.headers["cache-control"] == "private, no-cache"
    rendering.resolve_thumbnail.assert_called_once_with(fxt_get_project.id, fxt_ome_media.id, z=12, t=0)
    rendering.render_thumbnail_from_selection.assert_called_once_with(selection)

    not_modified = fxt_client.get(f"{url}/thumbnail", params=params, headers={"If-None-Match": '"thumb-etag"'})
    assert not_modified.status_code == 304
    assert not_modified.headers["etag"] == '"thumb-etag"'
    assert not_modified.headers["cache-control"] == "private, no-cache"
    rendering.render_thumbnail_from_selection.assert_called_once()

    assert fxt_client.get(f"{url}/binary", params=params).status_code == 400


@pytest.mark.parametrize("by_plane_id", [False, True])
@pytest.mark.parametrize("has_annotations", [False, True])
def test_get_registered_ome_plane_annotations(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_ome_media,
    fxt_ome_plane,
    fxt_client,
    by_plane_id,
    has_annotations,
):
    requested_media = fxt_ome_plane if by_plane_id else fxt_ome_media
    fxt_media_service.get_media_by_id.return_value = requested_media
    fxt_media_service.get_ome_plane.return_value = fxt_ome_plane
    fxt_dataset_service.get_dataset_item_by_id.return_value = MagicMock(
        spec=DatasetItem,
        annotation_data=[] if has_annotations else None,
        user_reviewed=True,
        prediction_model_id=None,
        subset=DatasetItemSubset.TRAINING,
    )
    response = fxt_client.get(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{requested_media.id}/annotations",
        params={} if by_plane_id else {"z": 12, "t": 0},
    )
    assert response.status_code == (200 if has_annotations else 404)
    if has_annotations:
        assert response.json()["annotations"] == []
        assert response.json()["subset"] == "training"
    fxt_dataset_service.get_dataset_item_by_id.assert_called_once_with(
        project_id=fxt_get_project.id,
        dataset_item_id=fxt_ome_plane.id,
    )
    fxt_dataset_service.register_ome_plane.assert_not_called()


@pytest.mark.parametrize("by_plane_id", [False, True])
def test_delete_registered_ome_plane_annotations(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_ome_media,
    fxt_ome_plane,
    fxt_client,
    by_plane_id,
):
    requested_media = fxt_ome_plane if by_plane_id else fxt_ome_media
    fxt_media_service.get_media_by_id.return_value = requested_media
    fxt_media_service.get_ome_plane.return_value = fxt_ome_plane
    response = fxt_client.delete(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{requested_media.id}/annotations",
        params={} if by_plane_id else {"z": 12, "t": 0},
    )
    assert response.status_code == 204
    fxt_dataset_service.delete_dataset_item_annotations.assert_called_once_with(
        project=fxt_get_project,
        dataset_item_id=fxt_ome_plane.id,
    )


@pytest.mark.parametrize(
    ("suffix", "method"),
    [("annotations", "get"), ("annotations", "post"), ("annotations", "delete"), ("thumbnail", "get")],
)
def test_ome_plane_requests_forward_project_scope(
    fxt_get_project,
    fxt_project_service,
    fxt_media_service,
    fxt_dataset_service,
    fxt_client,
    suffix,
    method,
):
    media_id = uuid4()
    fxt_media_service.get_media_by_id.side_effect = ResourceNotFoundError(ResourceType.MEDIA, str(media_id))
    fxt_media_service.get_media_thumbnail_path_by_id.side_effect = ResourceNotFoundError(
        ResourceType.MEDIA, str(media_id)
    )
    response = fxt_client.request(
        method,
        f"/api/projects/{fxt_get_project.id}/dataset/media/{media_id}/{suffix}",
        **({"json": {"annotations": []}} if method == "post" else {}),
    )
    assert response.status_code == 404
    lookup = (
        fxt_media_service.get_media_thumbnail_path_by_id if suffix == "thumbnail" else fxt_media_service.get_media_by_id
    )
    lookup.assert_called_once_with(project_id=fxt_get_project.id, media_id=media_id)
    fxt_dataset_service.register_ome_plane.assert_not_called()


def test_ome_plane_response_contract(fxt_get_project, fxt_media_service, fxt_ome_plane, fxt_client):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_plane
    response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_plane.id}")
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == "ome_plane"
    assert body["ome_image_id"] == str(fxt_ome_plane.ome_image_id)
    assert (body["z_index"], body["t_index"]) == (12, 0)
    assert "frame_index" not in body


@pytest.mark.parametrize(("query", "expected"), [("z=12", 400), ("z=0&t=0&frame_index=0", 400)])
def test_ome_plane_thumbnail_selector_validation(
    fxt_get_project,
    fxt_project_service,
    fxt_media_service,
    fxt_ome_media,
    fxt_client,
    query,
    expected,
):
    response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/thumbnail?{query}")
    assert response.status_code == expected


@pytest.mark.parametrize(
    ("extension", "expected"),
    [
        ("a.ome.tiff", ImageFormat.OME_TIFF),
        ("OME.TIF", ImageFormat.OME_TIF),
        ("b.tiff", ImageFormat.TIFF),
        ("tif", ImageFormat.TIF),
        ("jpeg", ImageFormat.JPEG),
        ("mp4", VideoFormat.MP4),
    ],
)
def test_parse_compound_media_format(extension, expected):
    from app.api.routers.media import _parse_media_format

    assert _parse_media_format(extension) == expected


@pytest.mark.parametrize(
    ("filename", "expected_format", "expected_archive"),
    [
        ("specimen.ome.tiff", ImageFormat.OME_TIFF, False),
        ("specimen.OME.TIF", ImageFormat.OME_TIF, False),
        ("specimen.ome.zip", ImageFormat.OME_TIFF, True),
        ("specimen.zarr.zip", ImageFormat.OME_ZARR, True),
        ("specimen.OME.ZARR.ZIP", ImageFormat.OME_ZARR, True),
        ("specimen.zip", None, True),
    ],
)
@pytest.mark.parametrize("resumable", [False, True])
def test_upload_ome(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_ome_media,
    fxt_create_upload,
    fxt_upload_service,
    fxt_client,
    fxt_upload_max_size,
    filename,
    expected_format,
    expected_archive,
    resumable,
):
    fxt_media_service.create_ome_image.return_value = fxt_ome_media
    url = f"/api/projects/{fxt_get_project.id}/dataset/media"
    upload_id = None
    if resumable:
        upload_id = fxt_create_upload(filename)
        response = fxt_client.post(f"{url}:from-upload", json={"upload_id": str(upload_id)})
    else:
        response = fxt_client.post(url, files={"file": (filename, b"pixels", "application/octet-stream")})
    assert response.status_code == 201
    assert response.json()["type"] == "ome_image"
    kwargs = fxt_media_service.create_ome_image.call_args.kwargs
    assert kwargs["name"] == "specimen"
    assert kwargs["image_format"] == expected_format
    assert kwargs["archive"] == expected_archive
    assert kwargs["max_size"] == fxt_upload_max_size
    if upload_id is not None:
        assert kwargs["data"] == fxt_upload_service.path_for(upload_id)
        assert fxt_client.get(f"/api/uploads/{upload_id}").json()["state"] == "consumed"
    fxt_media_service.create_image.assert_not_called()
    fxt_dataset_service.create_dataset_item.assert_not_called()


@pytest.mark.parametrize(
    ("error", "expected"),
    [(InvalidImageError("bad metadata"), 422), (OmeMediaTooLargeError("too large"), 413)],
)
@pytest.mark.parametrize("resumable", [False, True])
def test_ome_upload_errors(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_create_upload,
    fxt_client,
    error,
    expected,
    resumable,
):
    fxt_media_service.create_ome_image.side_effect = error
    url = f"/api/projects/{fxt_get_project.id}/dataset/media"
    if resumable:
        upload_id = fxt_create_upload("bad.ome.tiff")
        response = fxt_client.post(f"{url}:from-upload", json={"upload_id": str(upload_id)})
        assert fxt_client.get(f"/api/uploads/{upload_id}").json()["state"] == "completed"
    else:
        response = fxt_client.post(url, files={"file": ("bad.ome.tiff", b"invalid")})
    assert response.status_code == expected
    assert response.json()["detail"] == str(error)
    fxt_dataset_service.create_dataset_item.assert_not_called()


def test_ome_commit_failure_discards_ingest(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_ome_media,
    fxt_create_upload,
    fxt_upload_service,
    fxt_client,
):
    upload_id = fxt_create_upload("specimen.ome.tiff")
    fxt_media_service.create_ome_image.return_value = fxt_ome_media
    fxt_media_service.db_session.commit.side_effect = RuntimeError("commit failed")
    storage = fxt_media_service.get_media_storage.return_value
    with pytest.raises(RuntimeError, match="commit failed"):
        fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )
    fxt_media_service.db_session.rollback.assert_called_once()
    fxt_media_service.discard_ome_image.assert_called_once_with(
        fxt_get_project.id, fxt_ome_media.id, storage, fxt_upload_service.path_for(upload_id)
    )
    assert fxt_client.get(f"/api/uploads/{upload_id}").json()["state"] == "completed"


@pytest.mark.parametrize("filename", [".ome.tiff", ".ome.tif", ".ome.zip", ".zarr.zip", ".ome.zarr.zip", ".zip"])
def test_ome_filename_requires_stem(
    fxt_get_project,
    fxt_media_service,
    fxt_dataset_service,
    fxt_client,
    filename,
):
    from fastapi import HTTPException

    from app.api.upload_utils import split_upload_filename

    url = f"/api/projects/{fxt_get_project.id}/dataset/media"
    response = fxt_client.post(url, files={"file": (filename, b"pixels")})
    assert response.status_code == 422
    fxt_media_service.create_ome_image.assert_not_called()
    with pytest.raises(HTTPException) as error:
        split_upload_filename(filename)
    assert error.value.status_code == 422


def test_ome_binary_display_rejected(fxt_get_project, fxt_media_service, fxt_ome_media, fxt_client):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    response = fxt_client.get(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/binary", params={"raw": False}
    )
    assert response.status_code == 400
    assert "raw=true" in response.json()["detail"]
    fxt_media_service.get_media_storage.assert_not_called()
    fxt_media_service.get_media_binary_path_by_id.assert_not_called()


def test_ome_binary_raw_streams_single_file(fxt_get_project, fxt_media_service, fxt_ome_media, fxt_client, tmp_path):
    raw_file = tmp_path / f"{fxt_ome_media.id}.ome.tiff"
    raw_file.write_bytes(b"II*\x00fake-ome-tiff-payload")
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    fxt_media_service.get_media_storage.return_value = MediaStorage(root=raw_file)

    response = fxt_client.get(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/binary", params={"raw": True}
    )
    assert response.status_code == 200
    assert response.content == b"II*\x00fake-ome-tiff-payload"
    assert "image/tiff" in response.headers.get("content-type", "")
    assert f"{fxt_ome_media.name}.{fxt_ome_media.format.value.lower()}" in response.headers.get(
        "content-disposition", ""
    )
    fxt_media_service.get_media_storage.assert_called_once_with(project_id=fxt_get_project.id, media=fxt_ome_media)


def test_ome_binary_raw_rejects_multi_file_directory(
    fxt_get_project, fxt_media_service, fxt_ome_media, fxt_client, tmp_path
):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    fxt_media_service.get_media_storage.return_value = MediaStorage(root=tmp_path, entrypoint=Path("main.ome.tiff"))

    response = fxt_client.get(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/binary", params={"raw": True}
    )
    assert response.status_code == 400
    assert "Multi-file OME" in response.json()["detail"]


def test_ome_binary_raw_missing_file_returns_404(
    fxt_get_project, fxt_media_service, fxt_ome_media, fxt_client, tmp_path
):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_media
    fxt_media_service.get_media_storage.return_value = MediaStorage(root=tmp_path / "missing.ome.tiff")

    response = fxt_client.get(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/binary", params={"raw": True}
    )
    assert response.status_code == 404


def test_ome_plane_binary_rejected_even_with_raw(fxt_get_project, fxt_media_service, fxt_ome_plane, fxt_client):
    fxt_media_service.get_media_by_id.return_value = fxt_ome_plane
    response = fxt_client.get(
        f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_plane.id}/binary", params={"raw": True}
    )
    assert response.status_code == 400
    assert "OME planes do not support binary retrieval" in response.json()["detail"]


@pytest.fixture
def fxt_video_frame_media():
    return VideoFrame(
        id=uuid4(),
        type=MediaType.VIDEO_FRAME,
        project_id=uuid4(),
        name="test_video_frame_3",
        format=VideoFormat.MP4,
        width=1024,
        height=768,
        size=2048,
        frame_index=3,
        video_id=uuid4(),
        source_id=uuid4(),
        annotation_status=MediaAnnotationStatus(has_annotations=True),
    )


@pytest.fixture
def fxt_project_service(fxt_app) -> MagicMock:
    project_service = MagicMock(spec=ProjectService)
    fxt_app.dependency_overrides[get_project_service] = lambda: project_service
    return project_service


@pytest.fixture(autouse=True)
def fxt_upload_max_size(fxt_app) -> int:
    max_size = 10 * 1024 * 1024
    fxt_app.dependency_overrides[get_upload_max_size] = lambda: max_size
    return max_size


@pytest.fixture
def fxt_dataset_service(fxt_app) -> MagicMock:
    dataset_service = MagicMock(spec=DatasetService)
    fxt_app.dependency_overrides[get_dataset_service] = lambda: dataset_service
    return dataset_service


@pytest.fixture
def fxt_dataset_view_service(fxt_app) -> MagicMock:
    dataset_view_service = MagicMock(spec=DatasetViewService)
    fxt_app.dependency_overrides[get_dataset_view_service] = lambda: dataset_view_service
    return dataset_view_service


@pytest.fixture
def fxt_media_prediction_service(fxt_app) -> MagicMock:
    media_prediction_service = MagicMock(spec=MediaPredictionService)
    fxt_app.dependency_overrides[get_media_prediction_service] = lambda: media_prediction_service
    return media_prediction_service


@pytest.fixture
def fxt_media_segment_service(fxt_app) -> MagicMock:
    media_segment_service = MagicMock(spec=MediaSegmentService)
    fxt_app.dependency_overrides[get_media_segment_service] = lambda: media_segment_service
    return media_segment_service


@pytest.fixture
def fxt_inference_media_limit(fxt_app) -> Callable[[int], None]:
    def set_limit(limit: int) -> None:
        fxt_app.dependency_overrides[get_inference_media_limit] = lambda: limit

    return set_limit


def test_convert_image_to_view(fxt_image_media) -> None:
    view = MediaViewAdapter.validate_python(fxt_image_media, from_attributes=True)
    assert view == ImageView(
        id=fxt_image_media.id,
        name=fxt_image_media.name,
        type=fxt_image_media.type,
        format=fxt_image_media.format,
        width=fxt_image_media.width,
        height=fxt_image_media.height,
        size=fxt_image_media.size,
        source_id=fxt_image_media.source_id,
        annotation_status=MediaAnnotationStatusView(has_annotations=False),
    )


def test_convert_video_to_view(fxt_video_media) -> None:
    view = MediaViewAdapter.validate_python(fxt_video_media, from_attributes=True)
    assert view == VideoView(
        id=fxt_video_media.id,
        name=fxt_video_media.name,
        type=fxt_video_media.type,
        format=fxt_video_media.format,
        width=fxt_video_media.width,
        height=fxt_video_media.height,
        size=fxt_video_media.size,
        fps=fxt_video_media.fps,
        frame_count=fxt_video_media.frame_count,
        annotated_frame_count=100,
        source_id=fxt_video_media.source_id,
        duration=fxt_video_media.duration,
        annotation_status=VideoAnnotationStatusView(has_annotations=True, annotated_video_frames=100),
    )


def test_convert_video_frame_to_view(fxt_video_frame_media) -> None:
    view = MediaViewAdapter.validate_python(fxt_video_frame_media, from_attributes=True)
    assert view == VideoFrameView(
        id=fxt_video_frame_media.id,
        name=fxt_video_frame_media.name,
        type=fxt_video_frame_media.type,
        format=fxt_video_frame_media.format,
        width=fxt_video_frame_media.width,
        height=fxt_video_frame_media.height,
        size=fxt_video_frame_media.size,
        frame_index=fxt_video_frame_media.frame_index,
        video_id=fxt_video_frame_media.video_id,
        source_id=fxt_video_frame_media.source_id,
        annotation_status=MediaAnnotationStatusView(has_annotations=True),
    )


class TestMediaEndpoints:
    def test_create_media_no_file(
        self, fxt_get_project, fxt_image_media, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        response = fxt_client.post(f"/api/projects/{uuid4()}/dataset/media")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.create_image.assert_not_called()
        fxt_media_service.create_video.assert_not_called()
        fxt_dataset_service.create_dataset_item.assert_not_called()

    @pytest.mark.parametrize("image_format", ["jpg", "jpeg", "bmp", "png", "tiff", "tif", "webp", "jfif"])
    def test_create_image_success(
        self,
        fxt_get_project,
        fxt_image_media,
        fxt_media_service,
        fxt_dataset_service,
        fxt_client,
        image_format,
    ):
        fxt_media_service.create_image.return_value = fxt_image_media

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media",
            files={"file": (f"test_file.{image_format}", BytesIO(b"123"), "image/jpeg")},
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json() == {
            "type": "image",
            "format": "jpg",
            "height": 768,
            "id": str(fxt_image_media.id),
            "name": "test_image",
            "size": 2048,
            "source_id": str(fxt_image_media.source_id),
            "width": 1024,
            "annotation_status": {"has_annotations": False},
        }
        fxt_media_service.create_image.assert_called_once()
        metadata: ImageMetadata = fxt_media_service.create_image.call_args.args[0]
        assert metadata.project_id == fxt_get_project.id
        assert metadata.name == "test_file"
        assert metadata.image_format == ImageFormat(image_format)
        assert metadata.data
        fxt_dataset_service.create_dataset_item.assert_called_once_with(
            project_id=fxt_get_project.id,
            task=fxt_get_project.task,
            media=fxt_image_media,
            user_reviewed=False,
        )

    @pytest.mark.parametrize("image_format", ["svg"])
    def test_create_image_unsupported_image_format(
        self,
        fxt_get_project,
        fxt_media_service,
        fxt_dataset_service,
        fxt_client,
        image_format,
    ):
        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media",
            files={"file": (f"test_file.{image_format}", BytesIO(b"123"), "image/jpeg")},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.create_image.assert_not_called()
        fxt_dataset_service.create_dataset_item.assert_not_called()

    def test_create_video_success(
        self, fxt_get_project, fxt_video_media, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        fxt_media_service.create_video.return_value = fxt_video_media

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media",
            files={"file": ("test_file.mp4", BytesIO(b"123"), "video/mp4")},
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json() == {
            "type": "video",
            "format": "mp4",
            "height": 768,
            "id": str(fxt_video_media.id),
            "name": "test_video",
            "size": 2048,
            "source_id": str(fxt_video_media.source_id),
            "width": 1024,
            "fps": 25.0,
            "frame_count": 1000,
            "annotated_frame_count": 100,
            "duration": 40,
            "annotation_status": {"has_annotations": True, "annotated_video_frames": 100},
        }
        fxt_media_service.create_video.assert_called_once_with(
            project_id=fxt_get_project.id,
            data=ANY,
            name="test_file",
            video_format="mp4",
        )
        fxt_dataset_service.create_dataset_item.assert_not_called()

    def test_create_image_from_upload(
        self,
        fxt_get_project,
        fxt_image_media,
        fxt_media_service,
        fxt_dataset_service,
        fxt_upload_service,
        fxt_create_upload,
        fxt_client,
    ):
        upload_id = fxt_create_upload("../test_file.jpg")
        upload_path = fxt_upload_service.path_for(upload_id)
        fxt_media_service.create_image.return_value = fxt_image_media

        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["id"] == str(fxt_image_media.id)
        metadata: ImageMetadata = fxt_media_service.create_image.call_args.args[0]
        assert metadata.project_id == fxt_get_project.id
        assert metadata.name == "test_file"
        assert metadata.image_format == ImageFormat.JPG
        # The uploaded file is handed over by path, to be moved rather than copied
        assert metadata.data == upload_path
        fxt_dataset_service.create_dataset_item.assert_called_once_with(
            project_id=fxt_get_project.id,
            task=fxt_get_project.task,
            media=fxt_image_media,
            user_reviewed=False,
        )
        assert fxt_client.get(f"/api/uploads/{upload_id}").json()["state"] == "consumed"
        # An upload can be consumed only once
        retry = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )
        assert retry.status_code == status.HTTP_410_GONE
        fxt_media_service.create_image.assert_called_once()

    def test_create_media_from_upload_with_name(
        self, fxt_get_project, fxt_image_media, fxt_media_service, fxt_create_upload, fxt_client
    ):
        upload_id = fxt_create_upload("test_file.png")
        fxt_media_service.create_image.return_value = fxt_image_media

        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload",
            json={"upload_id": str(upload_id), "name": "renamed"},
        )

        assert response.status_code == status.HTTP_201_CREATED
        metadata: ImageMetadata = fxt_media_service.create_image.call_args.args[0]
        assert metadata.name == "renamed"
        assert metadata.image_format == ImageFormat.PNG

    def test_create_video_from_upload(
        self,
        fxt_get_project,
        fxt_video_media,
        fxt_media_service,
        fxt_dataset_service,
        fxt_upload_service,
        fxt_create_upload,
        fxt_client,
    ):
        upload_id = fxt_create_upload("test_file.mp4")
        fxt_media_service.create_video.return_value = fxt_video_media

        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["type"] == "video"
        fxt_media_service.create_video.assert_called_once_with(
            project_id=fxt_get_project.id,
            data=fxt_upload_service.path_for(upload_id),
            name="test_file",
            video_format="mp4",
        )
        fxt_dataset_service.create_dataset_item.assert_not_called()

    @pytest.mark.parametrize("filename", ["test_file.svg", "test_file"])
    def test_create_media_from_upload_unsupported_format(
        self, fxt_get_project, fxt_media_service, fxt_create_upload, fxt_client, filename
    ):
        upload_id = fxt_create_upload(filename)

        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.create_image.assert_not_called()
        fxt_media_service.create_video.assert_not_called()
        # The upload is released, so that the client can delete it
        assert fxt_client.get(f"/api/uploads/{upload_id}").json()["state"] == "completed"

    def test_create_media_from_upload_invalid_image(
        self, fxt_get_project, fxt_media_service, fxt_upload_service, fxt_create_upload, fxt_client
    ):
        upload_id = fxt_create_upload("test_file.jpg")
        fxt_media_service.create_image.side_effect = InvalidImageError

        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert response.json()["detail"] == str(InvalidImageError())
        fxt_media_service.db_session.rollback.assert_called_once()
        fxt_media_service.db_session.commit.assert_not_called()
        assert fxt_client.get(f"/api/uploads/{upload_id}").json()["state"] == "completed"
        assert fxt_upload_service.path_for(upload_id).exists()

    def test_create_media_from_incomplete_upload(
        self, fxt_get_project, fxt_media_service, fxt_create_upload, fxt_client
    ):
        upload_id = fxt_create_upload("test_file.jpg", data=b"abc", length=10)

        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(upload_id)}
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        fxt_media_service.create_image.assert_not_called()

    @pytest.mark.usefixtures("fxt_upload_service")
    def test_create_media_from_unknown_upload(self, fxt_get_project, fxt_media_service, fxt_client):
        response = fxt_client.post(
            f"/api/projects/{fxt_get_project.id}/dataset/media:from-upload", json={"upload_id": str(uuid4())}
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.create_image.assert_not_called()

    def test_list_media(self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media")

        assert response.status_code == status.HTTP_200_OK
        assert [item["annotation_status"] for item in response.json()["items"]] == [
            {"has_annotations": False},
            {"has_annotations": True, "annotated_video_frames": 100},
        ]
        fxt_media_service.count_media.assert_called_once_with(
            project=fxt_get_project,
            start_date=None,
            end_date=None,
            annotation_status=None,
            label_ids=None,
            subsets=None,
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10, offset=0, start_date=None, end_date=None, annotation_status=None, label_ids=None, subsets=None
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    def test_list_media_with_dataset_view_id(
        self,
        fxt_get_project,
        fxt_image_media,
        fxt_media_service,
        fxt_dataset_view_service,
        fxt_client,
    ):
        """When dataset_view_id is provided, the view-scoped service is used instead of the main media service."""
        dataset_view_id = uuid4()
        fxt_dataset_view_service.count_dataset_view_media.return_value = 1
        fxt_dataset_view_service.list_dataset_view_media.return_value = [fxt_image_media]

        response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media?dataset_view_id={dataset_view_id}")

        assert response.status_code == status.HTTP_200_OK
        fxt_dataset_view_service.count_dataset_view_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_view_id=dataset_view_id,
            filters=MediaFilters(
                limit=10, offset=0, start_date=None, end_date=None, annotation_status=None, label_ids=None, subsets=None
            ),
        )
        fxt_dataset_view_service.list_dataset_view_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_view_id=dataset_view_id,
            filters=MediaFilters(
                limit=10, offset=0, start_date=None, end_date=None, annotation_status=None, label_ids=None, subsets=None
            ),
        )
        fxt_media_service.count_media.assert_not_called()
        fxt_media_service.list_media.assert_not_called()

    def test_list_media_filtering_and_pagination(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media?limit=50&offset=2&start_date=2025-01-09T00:00:00Z&end_date=2025-12-31T23:59:59Z"
        )

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.count_media.assert_called_once_with(
            project=fxt_get_project,
            start_date=datetime(2025, 1, 9, 0, 0, 0, tzinfo=ZoneInfo("UTC")),
            end_date=datetime(2025, 12, 31, 23, 59, 59, tzinfo=ZoneInfo("UTC")),
            annotation_status=None,
            label_ids=None,
            subsets=None,
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=50,
                offset=2,
                start_date=datetime(2025, 1, 9, 0, 0, 0, tzinfo=ZoneInfo("UTC")),
                end_date=datetime(2025, 12, 31, 23, 59, 59, tzinfo=ZoneInfo("UTC")),
                annotation_status=None,
                label_ids=None,
                subsets=None,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    def test_list_media_naive_dates_are_normalized_to_utc(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media?start_date=2025-01-09T00:00:00&end_date=2025-12-31T23:59:59"
        )

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.count_media.assert_called_once_with(
            project=fxt_get_project,
            start_date=datetime(2025, 1, 9, 0, 0, 0, tzinfo=UTC),
            end_date=datetime(2025, 12, 31, 23, 59, 59, tzinfo=UTC),
            annotation_status=None,
            label_ids=None,
            subsets=None,
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=datetime(2025, 1, 9, 0, 0, 0, tzinfo=UTC),
                end_date=datetime(2025, 12, 31, 23, 59, 59, tzinfo=UTC),
                annotation_status=None,
                label_ids=None,
                subsets=None,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    @pytest.mark.parametrize("limit", [1000, 0, -20])
    def test_list_media_wrong_limit(self, fxt_get_project, fxt_media_service, fxt_client, limit):
        response = fxt_client.get(f"/api/projects/{uuid4()}/dataset/media?limit=${limit}")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media.assert_not_called()

    @pytest.mark.parametrize("offset", [-20])
    def test_list_media_wrong_offset(self, fxt_get_project, fxt_media_service, fxt_client, offset):
        response = fxt_client.get(f"/api/projects/{uuid4()}/dataset/media?offset=${offset}")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media.assert_not_called()

    def test_list_media_offset_overflow(self, fxt_get_project, fxt_media_service, fxt_client):
        """Integers larger than 2^31-1 must be rejected with 422, not cause a SQLite overflow 500."""
        huge_offset = 2**63  # exceeds the le=2_147_483_647 bound
        response = fxt_client.get(f"/api/projects/{uuid4()}/dataset/media?offset={huge_offset}")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media.assert_not_called()

    @pytest.mark.parametrize("offset", [-20])
    def test_list_media_wrong_dates(self, fxt_get_project, fxt_media_service, fxt_client, offset):
        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media?start_date=2025-12-31T23:59:59Z&end_date=2025-01-09T00:00:00Z"
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media.assert_not_called()

    def test_list_media_ids(self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client):
        """The whole filtered set is returned in one response, as ids only."""
        fxt_media_service.list_media_ids.return_value = (
            (fxt_image_media.id, fxt_image_media.type),
            (fxt_video_media.id, fxt_video_media.type),
        )

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/ids")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "items": [
                {"id": str(fxt_image_media.id), "type": fxt_image_media.type.value},
                {"id": str(fxt_video_media.id), "type": fxt_video_media.type.value},
            ]
        }
        fxt_media_service.list_media_ids.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=None,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        # No pagination means there is nothing to count.
        fxt_media_service.count_media.assert_not_called()

    def test_list_media_ids_applies_the_same_filters_as_list_media(
        self, fxt_get_project, fxt_image_media, fxt_media_service, fxt_client
    ):
        fxt_media_service.list_media_ids.return_value = ((fxt_image_media.id, fxt_image_media.type),)
        label_id = uuid4()

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/ids"
            f"?start_date=2025-01-09T00:00:00Z&end_date=2025-12-31T23:59:59Z"
            f"&annotation_status={DatasetItemAnnotationStatus.WITH_ANNOTATIONS.value}"
            f"&labels={label_id}&subsets={DatasetItemSubset.TRAINING.value}"
        )

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.list_media_ids.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                start_date=datetime(2025, 1, 9, 0, 0, 0, tzinfo=ZoneInfo("UTC")),
                end_date=datetime(2025, 12, 31, 23, 59, 59, tzinfo=ZoneInfo("UTC")),
                annotation_status=DatasetItemAnnotationStatus.WITH_ANNOTATIONS,
                label_ids=[label_id],
                subsets=[DatasetItemSubset.TRAINING.value],
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    def test_list_media_ids_with_dataset_view_id(
        self, fxt_get_project, fxt_image_media, fxt_media_service, fxt_dataset_view_service, fxt_client
    ):
        dataset_view_id = uuid4()
        fxt_dataset_view_service.list_dataset_view_media_ids.return_value = (
            (fxt_image_media.id, fxt_image_media.type),
        )

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/ids?dataset_view_id={dataset_view_id}"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"items": [{"id": str(fxt_image_media.id), "type": fxt_image_media.type.value}]}
        fxt_dataset_view_service.list_dataset_view_media_ids.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_view_id=dataset_view_id,
            filters=MediaFilters(
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=None,
            ),
        )
        fxt_media_service.list_media_ids.assert_not_called()

    def test_list_media_ids_wrong_dates(self, fxt_get_project, fxt_media_service, fxt_client):
        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/ids"
            f"?start_date=2025-12-31T23:59:59Z&end_date=2025-01-09T00:00:00Z"
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media_ids.assert_not_called()

    @pytest.mark.parametrize(
        "annotation_status",
        [
            DatasetItemAnnotationStatus.MISSING_ANNOTATIONS,
            DatasetItemAnnotationStatus.WITH_ANNOTATIONS,
        ],
    )
    def test_list_media_with_annotation_status(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client, annotation_status
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media?annotation_status={annotation_status}")

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.count_media.assert_called_once_with(
            project=fxt_get_project,
            start_date=None,
            end_date=None,
            annotation_status=annotation_status,
            label_ids=None,
            subsets=None,
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=None,
                end_date=None,
                annotation_status=annotation_status,
                label_ids=None,
                subsets=None,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    @pytest.mark.parametrize("subset", ["unassigned", "training", "validation", "testing"])
    def test_list_media_with_subset(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client, subset
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media?subsets={subset}")

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.count_media.assert_called_once_with(
            project=fxt_get_project,
            start_date=None,
            end_date=None,
            annotation_status=None,
            label_ids=None,
            subsets=[subset],
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=[subset],
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    def test_list_media_with_multiple_subsets(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media?subsets=training&subsets=validation")

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.count_media.assert_called_once_with(
            project=fxt_get_project,
            start_date=None,
            end_date=None,
            annotation_status=None,
            label_ids=None,
            subsets=["training", "validation"],
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=["training", "validation"],
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    def test_list_media_default_sort_direction(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media")

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=None,
                sort_by=MediaSortBy.UPLOAD_DATE,
                sort_direction=SortDirection.DESC,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    @pytest.mark.parametrize("sort_direction", [SortDirection.ASC, SortDirection.DESC])
    def test_list_media_with_sort_direction(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client, sort_direction
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media?sort_direction={sort_direction.value}")

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=None,
                sort_by=MediaSortBy.UPLOAD_DATE,
                sort_direction=sort_direction,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    @pytest.mark.parametrize("sort_by", list(MediaSortBy))
    def test_list_media_with_sort_by(
        self, fxt_get_project, fxt_image_media, fxt_video_media, fxt_media_service, fxt_client, sort_by
    ):
        fxt_media_service.count_media.return_value = 2
        fxt_media_service.list_media.return_value = [fxt_image_media, fxt_video_media]

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media?sort_by={sort_by.value}")

        assert response.status_code == status.HTTP_200_OK
        fxt_media_service.list_media.assert_called_once_with(
            project_id=fxt_get_project.id,
            filters=MediaFilters(
                limit=10,
                offset=0,
                start_date=None,
                end_date=None,
                annotation_status=None,
                label_ids=None,
                subsets=None,
                sort_by=sort_by,
                sort_direction=SortDirection.DESC,
            ),
            exclude_types=[MediaType.VIDEO_FRAME, MediaType.OME_PLANE],
        )

    def test_list_media_wrong_sort_by(self, fxt_get_project, fxt_media_service, fxt_client):
        response = fxt_client.get(f"/api/projects/{uuid4()}/dataset/media?sort_by=bogus")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media.assert_not_called()

    def test_list_media_wrong_sort_direction(self, fxt_get_project, fxt_media_service, fxt_client):
        response = fxt_client.get(f"/api/projects/{uuid4()}/dataset/media?sort_direction=bogus")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_service.list_media.assert_not_called()

    @pytest.mark.parametrize(
        "http_method, http_path, service_name, service_method",
        [
            ("get", f"/api/projects/{uuid4()}/dataset/media/invalid-id", "fxt_media_service", "get_media_by_id"),
            (
                "get",
                f"/api/projects/{uuid4()}/dataset/media/invalid-id/binary",
                "fxt_media_service",
                "get_media_binary_path_by_id",
            ),
            (
                "get",
                f"/api/projects/{uuid4()}/dataset/media/invalid-id/thumbnail",
                "fxt_media_service",
                "get_media_thumbnail_path",
            ),
            ("delete", f"/api/projects/{uuid4()}/dataset/media/invalid-id", "fxt_media_service", "delete_media"),
            (
                "post",
                f"/api/projects/{uuid4()}/dataset/media/invalid-id/annotations",
                "fxt_dataset_service",
                "set_dataset_item_annotations",
            ),
            (
                "get",
                f"/api/projects/{uuid4()}/dataset/media/invalid-id/annotations",
                "fxt_dataset_service",
                "get_dataset_item_by_id",
            ),
            (
                "get",
                f"/api/projects/{uuid4()}/dataset/media/invalid-id/annotations/statistics",
                "fxt_media_service",
                "get_media_annotation_statistics",
            ),
        ],
    )
    def test_invalid_ids(
        self, request, http_method, http_path, service_name, service_method, fxt_get_project, fxt_client
    ):
        service = request.getfixturevalue(service_name)
        response = getattr(fxt_client, http_method)(http_path)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        getattr(service, service_method).assert_not_called()

    def test_get_media_not_found(self, fxt_get_project, fxt_media_service, fxt_client):
        media_id = uuid4()
        fxt_media_service.get_media_by_id.side_effect = ResourceNotFoundError(ResourceType.MEDIA, str(media_id))

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media_id)}")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media_id)

    @pytest.mark.parametrize("has_annotations", [True, False])
    def test_get_image_success(self, fxt_image_media, fxt_get_project, fxt_media_service, fxt_client, has_annotations):
        fxt_media_service.get_media_by_id.return_value = fxt_image_media.model_copy(
            update={"annotation_status": MediaAnnotationStatus(has_annotations=has_annotations)}
        )

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_image_media.id)}")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "type": fxt_image_media.type,
            "format": fxt_image_media.format,
            "height": fxt_image_media.height,
            "id": str(fxt_image_media.id),
            "name": fxt_image_media.name,
            "size": fxt_image_media.size,
            "source_id": str(fxt_image_media.source_id),
            "width": fxt_image_media.width,
            "annotation_status": {"has_annotations": has_annotations},
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(
            project_id=fxt_get_project.id, media_id=fxt_image_media.id
        )

    def test_get_video_success(self, fxt_video_media, fxt_get_project, fxt_media_service, fxt_client):
        fxt_media_service.get_media_by_id.return_value = fxt_video_media

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_video_media.id)}")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "type": fxt_video_media.type,
            "format": fxt_video_media.format,
            "height": fxt_video_media.height,
            "id": str(fxt_video_media.id),
            "name": fxt_video_media.name,
            "size": fxt_video_media.size,
            "source_id": str(fxt_video_media.source_id),
            "width": fxt_video_media.width,
            "fps": fxt_video_media.fps,
            "frame_count": fxt_video_media.frame_count,
            "annotated_frame_count": 100,
            "duration": fxt_video_media.duration,
            "annotation_status": {"has_annotations": True, "annotated_video_frames": 100},
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(
            project_id=fxt_get_project.id, media_id=fxt_video_media.id
        )

    def test_get_video_frame_success(self, fxt_video_frame_media, fxt_get_project, fxt_media_service, fxt_client):
        fxt_media_service.get_media_by_id.return_value = fxt_video_frame_media

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_video_frame_media.id)}")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "type": fxt_video_frame_media.type,
            "format": fxt_video_frame_media.format,
            "height": fxt_video_frame_media.height,
            "id": str(fxt_video_frame_media.id),
            "name": fxt_video_frame_media.name,
            "size": fxt_video_frame_media.size,
            "source_id": str(fxt_video_frame_media.source_id),
            "width": fxt_video_frame_media.width,
            "video_id": str(fxt_video_frame_media.video_id),
            "frame_index": fxt_video_frame_media.frame_index,
            "annotation_status": {"has_annotations": True},
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(
            project_id=fxt_get_project.id, media_id=fxt_video_frame_media.id
        )

    def test_get_media_binary_not_found(self, fxt_get_project, fxt_media_service, fxt_client):
        media_id = uuid4()
        fxt_media_service.get_media_by_id.side_effect = ResourceNotFoundError(ResourceType.MEDIA, str(media_id))

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media_id)}/binary")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media_id)

    @pytest.mark.parametrize(
        "spec, media_type, format, suffix",
        [
            (Image, MediaType.IMAGE, ImageFormat.JPG, ".jpg"),
            (Video, MediaType.VIDEO, VideoFormat.MP4, ".mp4"),
            (VideoFrame, MediaType.VIDEO_FRAME, ImageFormat.JPG, ".jpg"),
        ],
    )
    def test_get_media_binary_success(
        self, fxt_get_project, fxt_media_service, fxt_client, spec, media_type, format, suffix
    ):
        media = MagicMock(spec=spec, id=uuid4(), format=format, type=media_type)
        type(media).name = PropertyMock(return_value="test")
        fxt_media_service.get_media_by_id.return_value = media

        temp_file_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp_file:
                temp_file_path = Path(tmp_file.name)
                fxt_media_service.get_media_binary_path_by_id.return_value = temp_file_path
                # needs_display_conversion is tested separately; mock it out so that
                # arbitrary (possibly non-image) temp files don't cause PIL errors here.
                with patch("app.api.routers.media.needs_display_conversion", return_value=False):
                    response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/binary")

        finally:
            if temp_file_path and os.path.exists(temp_file_path):
                os.unlink(temp_file_path)
        assert response.status_code == status.HTTP_200_OK

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_media_service.get_media_binary_path_by_id.assert_called_once_with(
            project_id=fxt_get_project.id, media_id=media.id
        )

    @pytest.mark.parametrize(
        "image_format, suffix",
        [
            (ImageFormat.TIF, ".tif"),
            (ImageFormat.PNG, ".png"),
        ],
    )
    def test_get_media_binary_normalizes_high_bit_depth(
        self, fxt_get_project, fxt_media_service, fxt_client, image_format, suffix
    ):
        """High bit depth images are normalized to 8-bit PNG on the fly, regardless of format."""
        import numpy as np

        media = MagicMock(spec=Image, id=uuid4(), format=image_format, type=MediaType.IMAGE)
        type(media).name = PropertyMock(return_value="test_16bit")
        fxt_media_service.get_media_by_id.return_value = media

        temp_file_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp_file:
                temp_file_path = Path(tmp_file.name)
                img = PILImage.fromarray(np.ones((10, 10), dtype="uint16") * 1000)
                img.save(temp_file_path)
                fxt_media_service.get_media_binary_path_by_id.return_value = temp_file_path
                response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/binary")
        finally:
            if temp_file_path and os.path.exists(temp_file_path):
                os.unlink(temp_file_path)

        assert response.status_code == status.HTTP_200_OK
        assert "image/png" in response.headers.get("content-type", "")

    def test_get_media_binary_converts_8bit_tiff_to_png(self, fxt_get_project, fxt_media_service, fxt_client):
        """Browsers cannot display TIFF, so even 8-bit TIFFs are served as PNG with the same pixels."""
        import numpy as np

        media = MagicMock(spec=Image, id=uuid4(), format=ImageFormat.TIFF, type=MediaType.IMAGE)
        type(media).name = PropertyMock(return_value="test_8bit")
        fxt_media_service.get_media_by_id.return_value = media
        pixels = np.arange(10 * 12 * 3, dtype=np.uint8).reshape(10, 12, 3)

        temp_file_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".tiff", delete=False) as tmp_file:
                temp_file_path = Path(tmp_file.name)
                PILImage.fromarray(pixels).save(temp_file_path)
                fxt_media_service.get_media_binary_path_by_id.return_value = temp_file_path
                response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/binary")
                raw_response = fxt_client.get(
                    f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/binary?raw=true"
                )
        finally:
            if temp_file_path and os.path.exists(temp_file_path):
                os.unlink(temp_file_path)

        assert response.status_code == status.HTTP_200_OK
        assert "image/png" in response.headers.get("content-type", "")
        np.testing.assert_array_equal(np.array(PILImage.open(BytesIO(response.content))), pixels)
        assert raw_response.status_code == status.HTTP_200_OK
        assert "image/tiff" in raw_response.headers.get("content-type", "")

    @pytest.mark.parametrize(
        "image_format, suffix",
        [
            (ImageFormat.TIF, ".tif"),
            (ImageFormat.PNG, ".png"),
        ],
    )
    def test_get_media_binary_raw_skips_normalization(
        self, fxt_get_project, fxt_media_service, fxt_client, image_format, suffix
    ):
        """When raw=true, the normalization function is never called regardless of format."""
        import numpy as np

        media = MagicMock(spec=Image, id=uuid4(), format=image_format, type=MediaType.IMAGE)
        type(media).name = PropertyMock(return_value="test_16bit")
        fxt_media_service.get_media_by_id.return_value = media

        temp_file_path = None
        try:
            with (
                tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp_file,
                patch("app.api.routers.media.convert_image_to_display_png_bytes") as mock_convert_image,
            ):
                temp_file_path = Path(tmp_file.name)
                img = PILImage.fromarray(np.ones((10, 10), dtype="uint16") * 1000)
                img.save(temp_file_path)
                fxt_media_service.get_media_binary_path_by_id.return_value = temp_file_path
                response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/binary?raw=true")
        finally:
            if temp_file_path and os.path.exists(temp_file_path):
                os.unlink(temp_file_path)

        assert response.status_code == status.HTTP_200_OK
        mock_convert_image.assert_not_called()

    def test_get_video_frame_binary_on_the_fly_annotated(self, fxt_get_project, fxt_media_service, fxt_client):
        video_id = uuid4()
        video_frame_id = uuid4()

        media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=100)
        fxt_media_service.get_media_by_id.return_value = media

        video_frame = MagicMock(spec=VideoFrame, id=video_frame_id, format=ImageFormat.JPG, type=MediaType.VIDEO_FRAME)
        type(video_frame).name = PropertyMock(return_value="test_10")
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = video_frame

        temp_file_path = None
        try:
            with (
                tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp_file,
                patch("app.api.routers.media.needs_display_conversion", return_value=False),
            ):
                temp_file_path = Path(tmp_file.name)
                fxt_media_service.get_media_binary_path_by_id.return_value = temp_file_path
                response = fxt_client.get(
                    f"/api/projects/{str(uuid4())}/dataset/media/{str(video_id)}/binary?frame_index=10"
                )
        finally:
            if temp_file_path and os.path.exists(temp_file_path):
                os.unlink(temp_file_path)
        assert response.status_code == status.HTTP_200_OK

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=video_id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=video_id, frame_index=10
        )
        fxt_media_service.get_media_binary_path_by_id.assert_called_once_with(
            project_id=fxt_get_project.id, media_id=video_frame_id
        )

    def test_get_video_frame_binary_on_the_fly_not_annotated(self, fxt_get_project, fxt_media_service, fxt_client):
        from PIL import Image

        video_id = uuid4()

        media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=100)
        type(media).name = PropertyMock(return_value="test")
        fxt_media_service.get_media_by_id.return_value = media

        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None
        test_image = Image.new("RGB", (64, 64), color="blue")
        fxt_media_service.get_frame_binary.return_value = test_image

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(video_id)}/binary?frame_index=10")
        assert response.status_code == status.HTTP_200_OK

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=video_id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=video_id, frame_index=10
        )
        fxt_media_service.get_frame_binary.assert_called_once_with(
            project_id=fxt_get_project.id, video=media, frame_index=10
        )
        fxt_media_service.get_media_binary_path_by_id.assert_not_called()

    def test_get_video_frame_binary_on_the_fly_index_exceeds(self, fxt_get_project, fxt_media_service, fxt_client):
        video_id = uuid4()

        media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=10)
        type(media).name = PropertyMock(return_value="test")
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(video_id)}/binary?frame_index=100")
        assert response.status_code == status.HTTP_400_BAD_REQUEST

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=video_id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_not_called()
        fxt_media_service.get_frame_binary.assert_not_called()
        fxt_media_service.get_media_binary_path_by_id.assert_not_called()

    @pytest.mark.parametrize(
        "media",
        [
            (MagicMock(spec=Image, id=uuid4(), format=ImageFormat.JPG, type=MediaType.IMAGE)),
            (MagicMock(spec=Video, id=uuid4(), format=VideoFormat.MP4, type=MediaType.VIDEO)),
            (MagicMock(spec=VideoFrame, id=uuid4(), format=ImageFormat.JPG, type=MediaType.VIDEO_FRAME)),
        ],
    )
    def test_get_media_thumbnail_not_found(self, fxt_project_service, fxt_media_service, fxt_client, media):
        project_id = uuid4()
        media_id = uuid4()
        fxt_media_service.get_media_thumbnail_path_by_id.return_value = Path("non_existent")
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.get(f"/api/projects/{str(project_id)}/dataset/media/{str(media_id)}/thumbnail")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_thumbnail_path_by_id.assert_called_once_with(
            project_id=project_id, media_id=media_id
        )
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=project_id, media_id=media_id)

    def test_get_pregenerated_thumbnail_success(self, fxt_media_service, fxt_client):
        # Create a temporary JPEG file to act as the thumbnail
        project_id = uuid4()
        media_id = uuid4()
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp_file:
            thumbnail_path = Path(tmp_file.name)
            img = PILImage.new("RGB", (64, 64), color="red")
            img.save(tmp_file, format="JPEG")

        try:
            fxt_media_service.get_media_thumbnail_path_by_id.return_value = thumbnail_path

            response = fxt_client.get(f"/api/projects/{project_id}/dataset/media/{media_id}/thumbnail")

            assert response.status_code == status.HTTP_200_OK
            assert response.headers["content-type"] == "image/jpeg"
            with open(thumbnail_path, "rb") as f:
                assert response.content == f.read()
            fxt_media_service.get_media_thumbnail_path_by_id.assert_called_once_with(
                project_id=project_id, media_id=media_id
            )
        finally:
            if thumbnail_path.exists():
                os.unlink(thumbnail_path)

    def test_get_video_frame_thumbnail_on_the_fly_annotated(self, fxt_project_service, fxt_media_service, fxt_client):
        # Create a temporary JPEG file to act as the thumbnail
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp_file:
            thumbnail_path = Path(tmp_file.name)
            img = PILImage.new("RGB", (64, 64), color="red")
            img.save(tmp_file, format="JPEG")

        try:
            project_id = uuid4()
            video_id = uuid4()
            video_frame_id = uuid4()

            project = MagicMock()

            media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=100)
            fxt_media_service.get_media_by_id.return_value = media

            fxt_media_service.get_media_thumbnail_path_by_id.side_effect = (Path("non_existent"), thumbnail_path)

            video_frame = MagicMock(spec=VideoFrame, id=video_frame_id, format=ImageFormat.JPG)
            type(video_frame).name = PropertyMock(return_value="test_10")
            fxt_project_service.get_project_by_id.return_value = project
            fxt_media_service.get_video_frame_by_video_id_and_index.return_value = video_frame

            response = fxt_client.get(
                f"/api/projects/{project_id}/dataset/media/{str(video_id)}/thumbnail?frame_index=10"
            )
            assert response.status_code == status.HTTP_200_OK

            fxt_media_service.get_media_by_id.assert_called_once_with(project_id=project_id, media_id=video_id)
            fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
                project=project, video_id=video_id, frame_index=10
            )
            fxt_media_service.get_media_thumbnail_path_by_id.assert_has_calls(
                [
                    call(project_id=project_id, media_id=video_id),
                    call(project_id=project_id, media_id=video_frame_id),
                ]
            )
        finally:
            if thumbnail_path.exists():
                os.unlink(thumbnail_path)

    def test_get_video_frame_thumbnail_on_the_fly_not_annotated(
        self, fxt_project_service, fxt_media_service, fxt_client
    ):
        video_id = uuid4()
        project_id = uuid4()

        project = MagicMock()

        fxt_media_service.get_media_thumbnail_path_by_id.return_value = Path("non_existent")

        media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=100)
        type(media).name = PropertyMock(return_value="test")
        fxt_media_service.get_media_by_id.return_value = media
        fxt_project_service.get_project_by_id.return_value = project

        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None
        test_image = PILImage.new("RGB", (64, 64), color="blue")
        fxt_media_service.get_frame_thumbnail.return_value = test_image

        response = fxt_client.get(
            f"/api/projects/{str(project_id)}/dataset/media/{str(video_id)}/thumbnail?frame_index=10"
        )
        assert response.status_code == status.HTTP_200_OK

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=project_id, media_id=video_id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=project, video_id=video_id, frame_index=10
        )
        fxt_media_service.get_frame_thumbnail.assert_called_once_with(project=project, video=media, frame_index=10)

    def test_get_video_frame_thumbnail_on_the_fly_index_exceeds(
        self, fxt_project_service, fxt_media_service, fxt_client
    ):
        video_id = uuid4()
        project_id = uuid4()

        fxt_media_service.get_media_thumbnail_path_by_id.return_value = Path("non_existent")

        media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=10)
        type(media).name = PropertyMock(return_value="test")
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.get(
            f"/api/projects/{str(project_id)}/dataset/media/{str(video_id)}/thumbnail?frame_index=100"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=project_id, media_id=video_id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_not_called()
        fxt_media_service.get_frame_thumbnail.assert_not_called()

    def test_delete_media_not_found(self, fxt_get_project, fxt_media_service, fxt_client):
        media_id = uuid4()
        fxt_media_service.delete_media.side_effect = ResourceNotFoundError(ResourceType.DATASET_ITEM, str(media_id))

        response = fxt_client.delete(f"/api/projects/{str(uuid4())}/dataset/media/{str(media_id)}")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.delete_media.assert_called_once_with(project=fxt_get_project, media_id=media_id)

    def test_delete_media_success(self, fxt_get_project, fxt_media_service, fxt_client):
        media_id = uuid4()
        response = fxt_client.delete(f"/api/projects/{str(uuid4())}/dataset/media/{str(media_id)}")

        assert response.status_code == status.HTTP_204_NO_CONTENT
        fxt_media_service.delete_media.assert_called_once_with(project=fxt_get_project, media_id=media_id)

    def test_bulk_delete_media_skips_not_found(self, fxt_get_project, fxt_media_service, fxt_client):
        media_id_1 = uuid4()
        media_id_2 = uuid4()
        media_id_3 = uuid4()

        fxt_media_service.delete_media.side_effect = [
            None,
            ResourceNotFoundError(ResourceType.MEDIA, str(media_id_2)),
            None,
        ]

        response = fxt_client.request(
            "DELETE",
            f"/api/projects/{str(uuid4())}/dataset/media",
            json={"media_ids": [str(media_id_1), str(media_id_2), str(media_id_3)]},
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT
        assert fxt_media_service.delete_media.call_count == 3
        fxt_media_service.delete_media.assert_has_calls(
            [
                call(project=fxt_get_project, media_id=media_id_1),
                call(project=fxt_get_project, media_id=media_id_2),
                call(project=fxt_get_project, media_id=media_id_3),
            ]
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_set_media_annotations_success(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        fxt_media_service.get_media_by_id.return_value = media
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.set_dataset_item_annotations.return_value = dataset_item

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json() == {
            "media_id": str(media.id),
            "annotations": [
                {
                    "confidences": None,
                    "labels": [{"id": str(label_id)}],
                    "shape": {"height": 10, "type": "rectangle", "width": 10, "x": 0, "y": 0},
                }
            ],
            "prediction_model_id": None,
            "user_reviewed": True,
            "subset": "unassigned",
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=media.id,
            annotations=annotations,
            user_reviewed=True,
            prediction_model_id=None,
        )

    def test_set_video_annotations_missing_frame_index(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        media = MagicMock(spec=Video, type=MediaType.VIDEO, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.set_dataset_item_annotations.assert_not_called()

    def test_set_video_annotations_index_exceeds(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        media = MagicMock(spec=Video, id=uuid4(), type=MediaType.VIDEO, frame_count=10)
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=100",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.set_dataset_item_annotations.assert_not_called()

    def test_set_video_annotations_existing_frame(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        video_frame_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media
        video_frame = MagicMock(
            spec=VideoFrame,
            id=video_frame_id,
        )
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = video_frame
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.set_dataset_item_annotations.return_value = dataset_item

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=10",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json() == {
            "media_id": str(video_frame_id),
            "annotations": [
                {
                    "confidences": None,
                    "labels": [{"id": str(label_id)}],
                    "shape": {"height": 10, "type": "rectangle", "width": 10, "x": 0, "y": 0},
                }
            ],
            "prediction_model_id": None,
            "user_reviewed": True,
            "subset": "unassigned",
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=media.id, frame_index=10
        )
        fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=video_frame_id,
            annotations=annotations,
            user_reviewed=True,
            prediction_model_id=None,
        )

    def test_set_video_annotations_extract_frame(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        video_frame_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None
        frame_binary = PILImage.new("RGB", (64, 64), color="red")
        fxt_media_service.get_frame_binary.return_value = frame_binary
        video_frame = MagicMock(
            spec=VideoFrame,
            id=video_frame_id,
            type=MediaType.VIDEO_FRAME,
        )
        fxt_media_service.save_video_frame.return_value = video_frame
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.set_dataset_item_annotations.return_value = dataset_item

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=10",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json() == {
            "media_id": str(video_frame_id),
            "annotations": [
                {
                    "confidences": None,
                    "labels": [{"id": str(label_id)}],
                    "shape": {"height": 10, "type": "rectangle", "width": 10, "x": 0, "y": 0},
                }
            ],
            "prediction_model_id": None,
            "user_reviewed": True,
            "subset": "unassigned",
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=media.id, frame_index=10
        )
        fxt_media_service.get_frame_binary.assert_called_once_with(
            project_id=fxt_get_project.id, video=media, frame_index=10
        )
        fxt_media_service.save_video_frame.assert_called_once_with(
            project=fxt_get_project, video=media, frame_index=10, frame_image=frame_binary
        )
        fxt_dataset_service.create_dataset_item.assert_called_once_with(
            project_id=fxt_get_project.id,
            task=fxt_get_project.task,
            media=video_frame,
            user_reviewed=True,
        )
        fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=video_frame_id,
            annotations=annotations,
            user_reviewed=True,
            prediction_model_id=None,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_set_media_annotations_label_not_found(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        fxt_media_service.get_media_by_id.return_value = media
        fxt_dataset_service.set_dataset_item_annotations.side_effect = AnnotationValidationError(str(label_id))

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=media.id,
            annotations=annotations,
            user_reviewed=True,
            prediction_model_id=None,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_set_media_annotations_not_found(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        fxt_media_service.get_media_by_id.return_value = media
        fxt_dataset_service.set_dataset_item_annotations.side_effect = ResourceNotFoundError(
            ResourceType.DATASET_ITEM, str(media.id)
        )

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=media.id,
            annotations=annotations,
            user_reviewed=True,
            prediction_model_id=None,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_set_media_annotations_with_subset(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        fxt_media_service.get_media_by_id.return_value = media
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.set_dataset_item_annotations.return_value = dataset_item
        updated_dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.TRAINING,
        )
        fxt_dataset_service.assign_dataset_item_subset.return_value = updated_dataset_item

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations, subset=DatasetItemSubset.TRAINING).model_dump(
                mode="json"
            ),
        )

        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["subset"] == "training"
        fxt_dataset_service.set_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=media.id,
            annotations=annotations,
            user_reviewed=True,
            prediction_model_id=None,
        )
        fxt_dataset_service.assign_dataset_item_subset.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_item_id=media.id,
            subset=DatasetItemSubset.TRAINING,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_set_media_annotations_with_subset_already_assigned_different(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        fxt_media_service.get_media_by_id.return_value = media
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.TRAINING,
        )
        fxt_dataset_service.set_dataset_item_annotations.return_value = dataset_item
        fxt_dataset_service.assign_dataset_item_subset.side_effect = SubsetAlreadyAssignedError

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations, subset=DatasetItemSubset.VALIDATION).model_dump(
                mode="json"
            ),
        )

        assert response.status_code == status.HTTP_409_CONFLICT
        fxt_dataset_service.assign_dataset_item_subset.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_item_id=media.id,
            subset=DatasetItemSubset.VALIDATION,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_set_media_annotations_without_subset(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        annotations = [
            DatasetItemAnnotation(
                labels=[LabelReference(id=label_id)],
                shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
            )
        ]
        fxt_media_service.get_media_by_id.return_value = media
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=annotations,
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.set_dataset_item_annotations.return_value = dataset_item

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations",
            json=SetMediaAnnotations(annotations=annotations).model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_201_CREATED
        fxt_dataset_service.assign_dataset_item_subset.assert_not_called()

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_get_media_annotations(self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client):
        label_id = uuid4()
        fxt_media_service.get_media_by_id.return_value = media
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=[
                DatasetItemAnnotation(
                    labels=[LabelReference(id=label_id)],
                    shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
                )
            ],
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.get_dataset_item_by_id.return_value = dataset_item

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "annotations": [
                {
                    "confidences": None,
                    "labels": [{"id": str(label_id)}],
                    "shape": {"height": 10, "type": "rectangle", "width": 10, "x": 0, "y": 0},
                }
            ],
            "prediction_model_id": None,
            "user_reviewed": True,
            "subset": "unassigned",
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.get_dataset_item_by_id.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_item_id=media.id,
        )

    def test_get_video_annotations_missing_frame_index(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_dataset_service.get_dataset_item_by_id.assert_not_called()

    def test_get_video_annotations_index_exceeds(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=10, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=100"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_dataset_service.get_dataset_item_by_id.assert_not_called()

    def test_get_video_annotations_existing_frame(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        video_frame_id = uuid4()
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media
        video_frame = MagicMock(
            spec=VideoFrame,
            id=video_frame_id,
        )
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = video_frame
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=[
                DatasetItemAnnotation(
                    labels=[LabelReference(id=label_id)],
                    shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
                )
            ],
            user_reviewed=True,
            prediction_model_id=None,
            subset=DatasetItemSubset.UNASSIGNED,
        )
        fxt_dataset_service.get_dataset_item_by_id.return_value = dataset_item

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=10"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "annotations": [
                {
                    "confidences": None,
                    "labels": [{"id": str(label_id)}],
                    "shape": {"height": 10, "type": "rectangle", "width": 10, "x": 0, "y": 0},
                }
            ],
            "prediction_model_id": None,
            "user_reviewed": True,
            "subset": "unassigned",
        }
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=media.id, frame_index=10
        )
        fxt_dataset_service.get_dataset_item_by_id.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_item_id=video_frame_id,
        )

    def test_get_video_annotations_frame_not_found(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        label_id = uuid4()
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None
        dataset_item = MagicMock(
            spec=DatasetItem,
            annotation_data=[
                DatasetItemAnnotation(
                    labels=[LabelReference(id=label_id)],
                    shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
                )
            ],
            user_reviewed=True,
            prediction_model_id=None,
        )
        fxt_dataset_service.get_dataset_item_by_id.return_value = dataset_item

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=10"
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=media.id, frame_index=10
        )
        fxt_dataset_service.get_dataset_item_by_id.assert_not_called()

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_get_media_annotations_not_found(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        fxt_media_service.get_media_by_id.return_value = media
        fxt_dataset_service.get_dataset_item_by_id.side_effect = ResourceNotFoundError(
            ResourceType.DATASET_ITEM, str(media.id)
        )

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.get_dataset_item_by_id.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_item_id=media.id,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_get_media_annotations_not_annotated(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        fxt_media_service.get_media_by_id.return_value = media
        dataset_item = MagicMock(spec=DatasetItem, annotation_data=None, user_reviewed=False, prediction_model_id=None)
        fxt_dataset_service.get_dataset_item_by_id.return_value = dataset_item

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.get_dataset_item_by_id.assert_called_once_with(
            project_id=fxt_get_project.id,
            dataset_item_id=media.id,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_delete_media_annotations(self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client):
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.delete(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_204_NO_CONTENT
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.delete_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=media.id,
        )

    def test_delete_video_annotations_missing_frame_index(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        media = MagicMock(spec=Video, type=MediaType.VIDEO, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.delete(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.delete_dataset_item_annotations.assert_not_called()

    def test_delete_video_annotations_index_exceeds(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=10, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.delete(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=100"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.delete_dataset_item_annotations.assert_not_called()

    def test_delete_video_annotations_existing_frame(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        video_frame_id = uuid4()
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media
        video_frame = MagicMock(
            spec=VideoFrame,
            id=video_frame_id,
        )
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = video_frame

        response = fxt_client.delete(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=10"
        )

        assert response.status_code == status.HTTP_204_NO_CONTENT
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.delete_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=video_frame_id,
        )

    def test_delete_video_annotations_frame_not_found(
        self, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        media = MagicMock(spec=Video, type=MediaType.VIDEO, frame_count=20, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = media
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None

        response = fxt_client.delete(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations?frame_index=10"
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.delete_dataset_item_annotations.assert_not_called()

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_delete_media_annotations_not_found(
        self, media, fxt_get_project, fxt_media_service, fxt_dataset_service, fxt_client
    ):
        fxt_media_service.get_media_by_id.return_value = media
        fxt_dataset_service.delete_dataset_item_annotations.side_effect = ResourceNotFoundError(
            ResourceType.DATASET_ITEM, str(media.id)
        )

        response = fxt_client.delete(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/annotations")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_dataset_service.delete_dataset_item_annotations.assert_called_once_with(
            project=fxt_get_project,
            dataset_item_id=media.id,
        )

    @pytest.mark.parametrize(
        "media",
        [
            MagicMock(spec=Image, type=MediaType.IMAGE, id=uuid4()),
            MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=uuid4()),
        ],
    )
    def test_list_video_frames_wrong_type(self, media, fxt_get_project, fxt_media_service, fxt_client):
        fxt_media_service.get_media_by_id.return_value = media

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media.id)}/frames")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media.id)
        fxt_media_service.list_annotated_video_frames_by_video_id.assert_not_called()

    def test_list_video_frames(self, fxt_get_project, fxt_media_service, fxt_client):
        video_frame_id = uuid4()
        label_id = uuid4()
        video = MagicMock(spec=Video, type=MediaType.VIDEO, id=uuid4())
        fxt_media_service.get_media_by_id.return_value = video

        dataset_item = MagicMock(
            spec=DatasetItem,
            user_reviewed=True,
            prediction_model_id=None,
            annotation_data=[
                DatasetItemAnnotation(
                    labels=[LabelReference(id=label_id)],
                    shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
                )
            ],
            subset=DatasetItemSubset.UNASSIGNED,
        )
        video_frame = MagicMock(spec=VideoFrame, type=MediaType.VIDEO_FRAME, id=video_frame_id, frame_index=5)

        fxt_media_service.list_annotated_video_frames_by_video_id.return_value = [(dataset_item, video_frame)]

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(video.id)}/frames?frame_index_from=1&frame_index_to=9"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == [
            {
                "media_id": str(video_frame_id),
                "frame_index": 5,
                "annotation_data": {
                    "annotations": [
                        {
                            "confidences": None,
                            "labels": [{"id": str(label_id)}],
                            "shape": {"height": 10, "type": "rectangle", "width": 10, "x": 0, "y": 0},
                        }
                    ],
                    "prediction_model_id": None,
                    "user_reviewed": True,
                    "subset": "unassigned",
                },
            }
        ]
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=video.id)
        fxt_media_service.list_annotated_video_frames_by_video_id.assert_called_once_with(
            project=fxt_get_project,
            video_id=video.id,
            frame_index_from=1,
            frame_index_to=9,
        )

    @pytest.mark.parametrize("frame_index", [None, 3])
    def test_media_predict(
        self,
        frame_index,
        fxt_get_project,
        fxt_media_prediction_service,
        fxt_inference_media_limit,
        fxt_client,
    ) -> None:
        label_id = uuid4()
        model_id = uuid4()
        media_id = uuid4()
        request = MediaListPredictionRequest(
            model_id=model_id,
            media=[
                MediaPredictionRequest(
                    media_id=media_id,
                    range=VideoRange(start_frame=frame_index, end_frame=frame_index, stride=1)
                    if frame_index is not None
                    else None,
                )
            ],
            device="AUTO",
        )

        fxt_inference_media_limit(10)

        fxt_media_prediction_service.predict_media.return_value = BatchInferenceResult(
            predictions=[
                BatchInferencePrediction(
                    media=BatchInferenceMedia(id=media_id, frame_index=frame_index),
                    prediction=[
                        DatasetItemAnnotation(
                            labels=[LabelReference(id=label_id)],
                            shape=Rectangle(type="rectangle", x=0, y=0, width=10, height=10),
                        )
                    ],
                )
            ]
        )

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media:predict",
            json=request.model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "predictions": [
                {
                    "media": {
                        "id": str(media_id),
                        "frame_index": frame_index,
                    },
                    "prediction": [
                        {
                            "confidences": None,
                            "labels": [
                                {
                                    "id": str(label_id),
                                },
                            ],
                            "shape": {
                                "height": 10,
                                "type": "rectangle",
                                "width": 10,
                                "x": 0,
                                "y": 0,
                            },
                        },
                    ],
                },
            ]
        }

        fxt_media_prediction_service.predict_media.assert_called_once_with(
            project=fxt_get_project,
            request=request,
            device=DeviceInfo(type=DeviceType.AUTO, name="AUTO", memory=None, index=None),
        )

    def test_media_predict_video_range_error(
        self, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ) -> None:
        media_id = uuid4()
        request = MediaListPredictionRequest(
            model_id=uuid4(),
            media=[MediaPredictionRequest(media_id=media_id, range=None)],
            device="AUTO",
        )

        fxt_inference_media_limit(10)

        fxt_media_prediction_service.predict_media.side_effect = VideoRangeError(
            resource_id=str(media_id), message="Frame range can be specified only for videos."
        )
        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media:predict",
            json=request.model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {"detail": "Frame range can be specified only for videos."}

        fxt_media_prediction_service.predict_media.assert_called_once_with(
            project=fxt_get_project,
            request=request,
            device=DeviceInfo(type=DeviceType.AUTO, name="AUTO", memory=None, index=None),
        )

    def test_media_predict_limit_exceeded(
        self, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ) -> None:
        media_id = uuid4()
        request = MediaListPredictionRequest(
            model_id=uuid4(),
            media=[
                MediaPredictionRequest(media_id=media_id, range=VideoRange(start_frame=0, end_frame=100, stride=10))
            ],
            device="AUTO",
        )

        fxt_inference_media_limit(3)

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media:predict",
            json=request.model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {
            "detail": "Too many media items to predict, requested number is 11 while limit is 3. "
            + "Please reduce the number of media or frame range size or set "
            + "INFERENCE_MEDIA_LIMIT environment variable with higher value ."
        }

        fxt_media_prediction_service.predict_media.assert_not_called()

    def test_media_predict_plane_range_limit_exceeded(
        self, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ):
        fxt_inference_media_limit(3)
        request = MediaListPredictionRequest(
            model_id=uuid4(),
            media=[
                MediaPredictionRequest(
                    media_id=uuid4(),
                    plane_range=PlaneRange(
                        z=IndexRange(start=0, end=3, stride=2),
                        t=IndexRange(start=0, end=1, stride=1),
                    ),
                )
            ],
            device="AUTO",
        )
        response = fxt_client.post(
            f"/api/projects/{uuid4()}/dataset/media:predict", json=request.model_dump(mode="json")
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "requested number is 4" in response.json()["detail"]
        fxt_media_prediction_service.predict_media.assert_not_called()

    def test_media_predict_huge_plane_range_rejected_without_overflow(
        self, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ):
        fxt_inference_media_limit(64)
        response = fxt_client.post(
            f"/api/projects/{uuid4()}/dataset/media:predict",
            json={
                "model_id": str(uuid4()),
                "device": "AUTO",
                "media": [
                    {
                        "media_id": str(uuid4()),
                        "plane_range": {"z": {"start": 0, "end": 10**30, "stride": 1}},
                    }
                ],
            },
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_prediction_service.predict_media.assert_not_called()

    def test_media_predict_plane_coordinates_in_response(
        self, fxt_get_project, fxt_media_prediction_service, fxt_client
    ):
        media_id = uuid4()
        request = MediaListPredictionRequest(
            model_id=uuid4(),
            media=[MediaPredictionRequest(media_id=media_id, plane_range=PlaneRange())],
            device="AUTO",
        )
        fxt_media_prediction_service.predict_media.return_value = BatchInferenceResult(
            predictions=[
                BatchInferencePrediction(media=BatchInferenceMedia(id=media_id, z_index=0, t_index=0), prediction=[])
            ]
        )
        response = fxt_client.post(
            f"/api/projects/{uuid4()}/dataset/media:predict", json=request.model_dump(mode="json")
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["predictions"][0]["media"] == {
            "id": str(media_id),
            "frame_index": None,
            "z_index": 0,
            "t_index": 0,
        }

    @pytest.mark.parametrize(
        "selection",
        [
            {"range": {"start_frame": 0, "end_frame": 1, "stride": 1}, "plane_range": {}},
            {"plane_range": {"z": {"start": 3, "end": 1, "stride": 1}}},
            {"plane_range": {"t": {"start": -1, "end": 1, "stride": 1}}},
            {"plane_range": {"z": {"start": 0, "end": 1, "stride": 0}}},
        ],
    )
    def test_media_predict_invalid_plane_range(self, fxt_get_project, fxt_client, selection):
        response = fxt_client.post(
            f"/api/projects/{uuid4()}/dataset/media:predict",
            json={"model_id": str(uuid4()), "device": "AUTO", "media": [{"media_id": str(uuid4()), **selection}]},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    @pytest.mark.parametrize(
        "error", [InvalidImageError("OME decode failed"), ValueError("OME output budget exceeded")]
    )
    def test_media_predict_ome_errors(self, fxt_get_project, fxt_media_prediction_service, fxt_client, error):
        fxt_media_prediction_service.predict_media.side_effect = error
        response = fxt_client.post(
            f"/api/projects/{uuid4()}/dataset/media:predict",
            json={"model_id": str(uuid4()), "device": "AUTO", "media": [{"media_id": str(uuid4()), "plane_range": {}}]},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json()["detail"] == str(error)

    def test_media_predict_inference_busy(
        self, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ) -> None:
        request = MediaListPredictionRequest(
            model_id=uuid4(),
            media=[MediaPredictionRequest(media_id=uuid4(), range=None)],
            device="AUTO",
        )

        fxt_inference_media_limit(10)

        fxt_media_prediction_service.predict_media.side_effect = InferenceBusyError()

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media:predict",
            json=request.model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert response.json() == {
            "detail": "Inference request timed out waiting for the model lock. Another inference is in "
            + "progress or model is not loaded yet."
        }

    def test_media_predict_with_confidence_threshold(
        self, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ) -> None:
        request = MediaListPredictionRequest(
            model_id=uuid4(),
            media=[MediaPredictionRequest(media_id=uuid4(), range=None)],
            device="AUTO",
            confidence_threshold=0.8,
        )

        fxt_inference_media_limit(10)
        fxt_media_prediction_service.predict_media.return_value = BatchInferenceResult(predictions=[])

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media:predict",
            json=request.model_dump(mode="json"),
        )

        assert response.status_code == status.HTTP_200_OK
        assert fxt_media_prediction_service.predict_media.call_args.kwargs["request"].confidence_threshold == 0.8

    @pytest.mark.parametrize("confidence_threshold", [-0.1, 1.5, "high"])
    def test_media_predict_invalid_confidence_threshold(
        self, confidence_threshold, fxt_get_project, fxt_media_prediction_service, fxt_inference_media_limit, fxt_client
    ) -> None:
        fxt_inference_media_limit(10)

        response = fxt_client.post(
            f"/api/projects/{str(uuid4())}/dataset/media:predict",
            json={
                "model_id": str(uuid4()),
                "media": [{"media_id": str(uuid4()), "range": None}],
                "device": "AUTO",
                "confidence_threshold": confidence_threshold,
            },
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        fxt_media_prediction_service.predict_media.assert_not_called()

    def test_media_embeddings_image_success(
        self, fxt_image_media, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_image_media
        fxt_media_segment_service.encode_media.return_value = b"embeddings-bytes"

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_image_media.id)}/embeddings")

        assert response.status_code == status.HTTP_200_OK
        assert response.headers.get("content-type") == "application/octet-stream"
        assert f"{fxt_image_media.id}_embeddings.safetensors" in response.headers.get("content-disposition", "")
        assert response.content == b"embeddings-bytes"

        fxt_media_service.get_media_by_id.assert_called_once_with(
            project_id=fxt_get_project.id, media_id=fxt_image_media.id
        )
        fxt_media_segment_service.encode_media.assert_called_once_with(
            project=fxt_get_project, media=fxt_image_media, device=DeviceInfo.cpu()
        )

    def test_media_embeddings_video_frame_success(
        self, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        video_id = uuid4()
        media = MagicMock(spec=Video, id=video_id, format=VideoFormat.MP4, type=MediaType.VIDEO, frame_count=100)
        fxt_media_service.get_media_by_id.return_value = media
        # No annotated frame exists, so a NotAnnotatedVideoFrame is segmented on the fly
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None
        fxt_media_segment_service.encode_media.return_value = b"frame-embeddings"

        response = fxt_client.get(
            f"/api/projects/{str(uuid4())}/dataset/media/{str(video_id)}/embeddings?frame_index=10"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers.get("content-type") == "application/octet-stream"
        assert f"{video_id}_10_embeddings.safetensors" in response.headers.get("content-disposition", "")
        assert response.content == b"frame-embeddings"

        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=video_id)
        fxt_media_service.get_video_frame_by_video_id_and_index.assert_called_once_with(
            project=fxt_get_project, video_id=video_id, frame_index=10
        )
        fxt_media_segment_service.encode_media.assert_called_once_with(
            project=fxt_get_project, media=ANY, device=DeviceInfo.cpu()
        )

    def test_media_embeddings_video_without_frame_index(
        self, fxt_video_media, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_video_media

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_video_media.id)}/embeddings")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {"detail": "Video frame index is not provided."}
        fxt_media_segment_service.encode_media.assert_not_called()

    def test_media_embeddings_media_not_found(
        self, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        media_id = uuid4()
        fxt_media_service.get_media_by_id.side_effect = ResourceNotFoundError(ResourceType.MEDIA, str(media_id))

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(media_id)}/embeddings")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_by_id.assert_called_once_with(project_id=fxt_get_project.id, media_id=media_id)
        fxt_media_segment_service.encode_media.assert_not_called()

    def test_media_embeddings_video_range_error(
        self, fxt_image_media, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_image_media
        fxt_media_segment_service.encode_media.side_effect = VideoRangeError(
            resource_id=str(fxt_image_media.id), message="Frame range can be specified only for videos."
        )

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_image_media.id)}/embeddings")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert response.json() == {"detail": "Frame range can be specified only for videos."}

    def test_media_embeddings_binary_not_found(
        self, fxt_image_media, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_image_media
        fxt_media_segment_service.encode_media.side_effect = BinaryNotFoundError(
            f"Media {str(fxt_image_media.id)} binary cannot be found"
        )

        response = fxt_client.get(f"/api/projects/{str(uuid4())}/dataset/media/{str(fxt_image_media.id)}/embeddings")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert response.json() == {"detail": f"Media {str(fxt_image_media.id)} binary cannot be found"}

    def test_media_embeddings_ome_container_without_plane_rejected(
        self, fxt_ome_media, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_media

        response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/embeddings")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Provide both z and t" in response.json()["detail"]
        fxt_media_segment_service.encode_media.assert_not_called()

    def test_media_embeddings_ome_unregistered_plane_success(
        self, fxt_ome_media, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_media
        fxt_media_service.get_ome_plane.return_value = None
        fxt_media_segment_service.encode_media.return_value = b"ome-plane-embeddings"

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/embeddings?z=1&t=2"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers.get("content-type") == "application/octet-stream"
        assert f"{fxt_ome_media.id}_z1_t2_embeddings.safetensors" in response.headers.get("content-disposition", "")
        assert response.content == b"ome-plane-embeddings"
        fxt_media_segment_service.encode_media.assert_called_once_with(
            project=fxt_get_project, media=ANY, device=DeviceInfo.cpu()
        )

    def test_media_embeddings_ome_registered_plane_success(
        self, fxt_ome_plane, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_plane
        fxt_media_segment_service.encode_media.return_value = b"registered-plane-embeddings"

        response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_plane.id}/embeddings")

        assert response.status_code == status.HTTP_200_OK
        assert f"{fxt_ome_plane.id}_embeddings.safetensors" in response.headers.get("content-disposition", "")
        assert response.content == b"registered-plane-embeddings"
        fxt_media_segment_service.encode_media.assert_called_once_with(
            project=fxt_get_project, media=fxt_ome_plane, device=DeviceInfo.cpu()
        )

    def test_media_embeddings_ome_unreadable_pixels_returns_422(
        self, fxt_ome_plane, fxt_get_project, fxt_media_service, fxt_media_segment_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_plane
        fxt_media_segment_service.encode_media.side_effect = InvalidImageError("Corrupted TIFF tile.")

        response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_plane.id}/embeddings")

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        assert response.json()["detail"] == "Corrupted TIFF tile."

    @pytest.mark.parametrize("media_fixture", ["fxt_image_media", "fxt_video_media", "fxt_ome_media"])
    def test_get_media_annotation_statistics_success(
        self, request, fxt_get_project, fxt_media_service, fxt_client, media_fixture
    ) -> None:
        media = request.getfixturevalue(media_fixture)
        fxt_media_service.get_media_by_id.return_value = media
        fxt_media_service.get_media_annotation_statistics.return_value = MediaAnnotationStatistics(
            annotation_count=42, unique_label_count=3
        )

        response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{media.id}/annotations/statistics")

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"annotation_count": 42, "unique_label_count": 3}
        fxt_media_service.get_media_annotation_statistics.assert_called_once_with(
            project_id=fxt_get_project.id, media=media
        )

    def test_get_media_annotation_statistics_video_frame_annotated(
        self, fxt_video_media, fxt_video_frame_media, fxt_get_project, fxt_media_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_video_media
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = fxt_video_frame_media
        fxt_media_service.get_media_annotation_statistics.return_value = MediaAnnotationStatistics(
            annotation_count=5, unique_label_count=2
        )

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_video_media.id}/annotations/statistics?frame_index=10"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"annotation_count": 5, "unique_label_count": 2}
        fxt_media_service.get_media_annotation_statistics.assert_called_once_with(
            project_id=fxt_get_project.id, media=fxt_video_frame_media
        )

    def test_get_media_annotation_statistics_video_frame_not_annotated(
        self, fxt_video_media, fxt_get_project, fxt_media_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_video_media
        fxt_media_service.get_video_frame_by_video_id_and_index.return_value = None

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_video_media.id}/annotations/statistics?frame_index=10"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"annotation_count": 0, "unique_label_count": 0}
        fxt_media_service.get_media_annotation_statistics.assert_not_called()

    def test_get_media_annotation_statistics_ome_plane_not_annotated(
        self, fxt_ome_media, fxt_get_project, fxt_media_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_media
        fxt_media_service.get_ome_plane.return_value = None

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations/statistics?z=1&t=2"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"annotation_count": 0, "unique_label_count": 0}
        fxt_media_service.get_media_annotation_statistics.assert_not_called()

    def test_get_media_annotation_statistics_ome_plane_annotated(
        self, fxt_ome_media, fxt_ome_plane, fxt_get_project, fxt_media_service, fxt_client
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_media
        fxt_media_service.get_ome_plane.return_value = fxt_ome_plane
        fxt_media_service.get_media_annotation_statistics.return_value = MediaAnnotationStatistics(
            annotation_count=4, unique_label_count=2
        )

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations/statistics?z=12&t=0"
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {"annotation_count": 4, "unique_label_count": 2}
        fxt_media_service.get_media_annotation_statistics.assert_called_once_with(
            project_id=fxt_get_project.id, media=fxt_ome_plane
        )

    def test_get_media_annotation_statistics_not_found(self, fxt_get_project, fxt_media_service, fxt_client) -> None:
        media_id = uuid4()
        fxt_media_service.get_media_by_id.side_effect = ResourceNotFoundError(ResourceType.MEDIA, str(media_id))

        response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{media_id}/annotations/statistics")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        fxt_media_service.get_media_annotation_statistics.assert_not_called()

    @pytest.mark.parametrize("query", ["z=0", "t=0", "z=0&t=0&frame_index=0"])
    def test_get_media_annotation_statistics_invalid_ome_selector(
        self, fxt_ome_media, fxt_get_project, fxt_media_service, fxt_client, query
    ) -> None:
        fxt_media_service.get_media_by_id.return_value = fxt_ome_media

        response = fxt_client.get(
            f"/api/projects/{fxt_get_project.id}/dataset/media/{fxt_ome_media.id}/annotations/statistics?{query}"
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        fxt_media_service.get_media_annotation_statistics.assert_not_called()

    @pytest.mark.parametrize("is_multi_file", [False, True])
    def test_ome_image_view_exposes_is_multi_file(
        self, fxt_ome_media, fxt_get_project, fxt_media_service, fxt_client, is_multi_file
    ) -> None:
        ome_media = fxt_ome_media.model_copy(update={"is_multi_file": is_multi_file})
        fxt_media_service.get_media_by_id.return_value = ome_media
        fxt_media_service.count_media.return_value = 1
        fxt_media_service.list_media.return_value = [ome_media]

        detail_response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media/{ome_media.id}")
        list_response = fxt_client.get(f"/api/projects/{fxt_get_project.id}/dataset/media")

        assert detail_response.status_code == status.HTTP_200_OK
        assert detail_response.json()["is_multi_file"] is is_multi_file
        assert list_response.status_code == status.HTTP_200_OK
        assert list_response.json()["items"][0]["is_multi_file"] is is_multi_file
