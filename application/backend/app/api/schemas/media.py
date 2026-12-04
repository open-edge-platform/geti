# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

from app.core.models import BaseRequiredIDNameModel, Pagination
from app.models import DatasetItemAnnotation, DatasetItemSubset, MediaFormat, MediaType
from app.models.ome import OmeChannelView


class MediaAnnotationStatusView(BaseModel):
    """
    Annotation status of an image or a video frame
    """

    has_annotations: bool = Field(description="Whether the media is annotated")


class VideoAnnotationStatusView(BaseModel):
    """
    Annotation status of a video, aggregated over its frames
    """

    has_annotations: bool = Field(description="Whether at least one frame of the video is annotated")
    annotated_video_frames: int = Field(description="Number of annotated frames of the video")


class OmeImageAnnotationStatusView(BaseModel):
    """
    Annotation status of an OME image, aggregated over its planes
    """

    has_annotations: bool = Field(description="Whether at least one plane of the OME image is annotated")
    annotated_ome_planes: int = Field(description="Number of annotated planes of the OME image")


class MediaAnnotationStatisticsView(BaseModel):
    """
    Pre-aggregated annotation statistics for a media item or container
    """

    annotation_count: int = Field(
        description=(
            "Total number of annotations on the media (or across all annotated frames/planes for containers), "
            "including empty ('No object') annotations"
        ),
        ge=0,
    )
    unique_label_count: int = Field(
        description=(
            "Number of unique labels used across the annotations, counting empty ('No object') as a distinct label"
        ),
        ge=0,
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "annotation_count": 42,
                "unique_label_count": 3,
            }
        }
    }


class ImageView(BaseRequiredIDNameModel):
    """
    Image
    """

    type: Literal[MediaType.IMAGE]
    format: MediaFormat
    width: int
    height: int
    size: int
    source_id: UUID | None = None
    annotation_status: MediaAnnotationStatusView

    model_config = {
        "json_schema_extra": {
            "example": {
                "id": "7b073838-99d3-42ff-9018-4e901eb047fc",
                "name": "img-010203",
                "type": "image",
                "format": "jpg",
                "width": 1280,
                "height": 720,
                "size": 2211840,
                "source_id": "c1feaabc-da2b-442e-9b3e-55c11c2c2ff3",
                "annotation_status": {"has_annotations": True},
            }
        }
    }


class VideoFrameView(BaseRequiredIDNameModel):
    """
    VideoFrame
    """

    type: Literal[MediaType.VIDEO_FRAME]
    format: MediaFormat
    width: int
    height: int
    size: int
    video_id: UUID
    frame_index: int
    source_id: UUID | None = None
    annotation_status: MediaAnnotationStatusView

    model_config = {
        "json_schema_extra": {
            "example": {
                "id": "7b073838-99d3-42ff-9018-4e901eb047fc",
                "name": "test_video_frame_4",
                "type": "video_frame",
                "format": "jpg",
                "width": 1280,
                "height": 720,
                "size": 2211840,
                "video_id": "7b073838-99d3-42ff-9018-4e901eb047fd",
                "frame_index": 4,
                "source_id": "c1feaabc-da2b-442e-9b3e-55c11c2c2ff3",
                "annotation_status": {"has_annotations": True},
            }
        }
    }


class VideoView(BaseRequiredIDNameModel):
    """
    Video
    """

    type: Literal[MediaType.VIDEO]
    format: MediaFormat
    width: int
    height: int
    size: int
    fps: float
    frame_count: int
    # TODO: remove in a future release, together with `Video.annotated_frame_count` in the domain model.
    annotated_frame_count: int = Field(deprecated="Use `annotation_status.annotated_video_frames` instead.")
    source_id: UUID | None = None
    duration: float
    annotation_status: VideoAnnotationStatusView

    model_config = {
        "json_schema_extra": {
            "example": {
                "id": "7b073838-99d3-42ff-9018-4e901eb047fd",
                "name": "test_video",
                "type": "video",
                "format": "avi",
                "width": 1280,
                "height": 720,
                "fps": 25.0,
                "frame_count": 100,
                "annotated_frame_count": 25,
                "duration": 4.0,
                "size": 2211840,
                "source_id": "c1feaabc-da2b-442e-9b3e-55c11c2c2ff3",
                "annotation_status": {"has_annotations": True, "annotated_video_frames": 25},
            }
        }
    }


class OmeImageView(BaseRequiredIDNameModel):
    """OME container; annotations belong to its planes rather than the container."""

    type: Literal[MediaType.OME_IMAGE]
    format: MediaFormat
    width: int
    height: int
    size: int
    size_z: int = Field(description="Number of Z slices in the OME image")
    size_c: int = Field(description="Number of channels in the OME image")
    size_t: int = Field(description="Number of timepoints in the OME image")
    is_multi_file: bool = Field(
        default=False,
        description="Whether the OME image is backed by a multi-file archive rather than a single OME-TIFF file",
    )
    source_id: UUID | None = None
    annotation_status: OmeImageAnnotationStatusView


class OmeChannelViewResponse(OmeChannelView):
    """API response containing resolved channel settings and their default/saved status."""


class OmePlaneView(BaseRequiredIDNameModel):
    """OME plane with level-zero dimensions and coordinates in its parent."""

    type: Literal[MediaType.OME_PLANE]
    format: MediaFormat
    width: int
    height: int
    size: int
    source_id: UUID | None = None
    ome_image_id: UUID
    z_index: int
    t_index: int
    annotation_status: MediaAnnotationStatusView


MediaView = Annotated[ImageView | VideoView | VideoFrameView | OmeImageView | OmePlaneView, Field(discriminator="type")]

MediaViewAdapter: TypeAdapter[MediaView] = TypeAdapter(MediaView)


class MediaWithPagination(BaseModel):
    """
    Media list with pagination info
    """

    items: list[MediaView]
    pagination: Pagination


class MediaIdentifier(BaseModel):
    """
    Minimal media descriptor: enough to act on a media item without fetching its metadata
    """

    id: UUID
    type: MediaType


class MediaIdentifiers(BaseModel):
    """
    Identifiers of every media matching a set of filters, without pagination
    """

    items: list[MediaIdentifier]


class SetMediaAnnotations(BaseModel):
    """Schema for setting media annotations"""

    annotations: list[DatasetItemAnnotation]
    subset: DatasetItemSubset | None = Field(
        None,
        description=(
            "Subset to assign to the dataset item. "
            "Ignored if the item already has the same subset assigned. "
            "Returns a conflict error if a different subset is already assigned."
        ),
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "annotations": [
                    {
                        "labels": [{"id": "d476573e-d43c-42a6-9327-199a9aa75c33"}],
                        "shape": {"type": "rectangle", "x": 10, "y": 20, "width": 100, "height": 200},
                    }
                ],
                "subset": "training",
            }
        }
    }


class BulkDeleteMedia(BaseModel):
    """Schema for deleting multiple media at once"""

    media_ids: list[UUID]

    model_config = {
        "json_schema_extra": {
            "example": {"media_ids": ["d476573e-d43c-42a6-9327-199a9aa75c33", "bbb782b7-8322-44e8-b6a9-90a5c9ee4bad"]}
        }
    }


class MediaAnnotations(BaseModel):
    """
    Media annotations with information about source
    """

    annotations: list[DatasetItemAnnotation]
    user_reviewed: bool
    prediction_model_id: UUID | None = None
    media_id: UUID | None = Field(None, exclude_if=lambda v: v is None)
    subset: DatasetItemSubset = DatasetItemSubset.UNASSIGNED

    model_config = {
        "json_schema_extra": {
            "example": {
                "media_id": "7b073838-99d3-42ff-9018-4e901eb047fc",
                "annotations": [
                    {
                        "labels": [{"id": "d476573e-d43c-42a6-9327-199a9aa75c33"}],
                        "shape": {"type": "rectangle", "x": 10, "y": 20, "width": 100, "height": 200},
                    }
                ],
                "user_reviewed": False,
                "prediction_model_id": None,
                "subset": "unassigned",
            }
        }
    }


class AnnotatedVideoFrame(BaseModel):
    media_id: UUID
    frame_index: int
    annotation_data: MediaAnnotations


class AnnotatedOmePlane(BaseModel):
    media_id: UUID
    ome_image_id: UUID
    z_index: int
    t_index: int
    annotation_data: MediaAnnotations


class OmePlanesWithPagination(BaseModel):
    items: list[AnnotatedOmePlane]
    pagination: Pagination
