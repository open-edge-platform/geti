# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
import bisect
from dataclasses import dataclass, field
from uuid import UUID

from loguru import logger
from sqlalchemy.orm import Session

from app.models import (
    BatchInferenceInput,
    BatchInferenceMedia,
    BatchInferencePrediction,
    BatchInferenceResult,
    DatasetItemAnnotation,
    Image,
    Project,
    VideoFrame,
)
from app.models.inference import InferenceResultKey
from app.models.media import Media, MediaListPredictionRequest, MediaType, OmeImage, OmePlane, Video, VideoRange
from app.models.system import DeviceInfo
from app.services.ome.projection import format_ome_inference_budget_error, projected_plane_bytes
from app.settings import DEFAULT_OME_INFERENCE_MAX_BYTES

from .base import BaseSessionManagedService, ResourceError, ResourceNotFoundError, ResourceType
from .inference import InferenceServer
from .label_service import LabelService
from .media_numpy_loader import MediaNumpyLoader
from .media_service import MediaService


@dataclass(frozen=True)
class Frame:
    frame_index: int
    skip: bool
    annotated_frame: VideoFrame | None = None


class VideoRangeError(ResourceError):
    def __init__(self, resource_id: str, message: str):
        super().__init__(ResourceType.MEDIA, resource_id, message)


@dataclass(frozen=True)
class LoadedMedia:
    single_media: list[Image | VideoFrame | OmePlane]
    video_frames: dict[Video, list[Frame]]
    ome_planes: dict[OmeImage, list[tuple[int, int]]] = field(default_factory=dict)


class MediaPredictionService(BaseSessionManagedService):
    def __init__(
        self,
        label_service: LabelService,
        media_service: MediaService,
        inference_server: InferenceServer,
        inference_keyframe_stride: int,
        media_numpy_loader: MediaNumpyLoader,
        db_session: Session | None = None,
        ome_max_bytes: int = DEFAULT_OME_INFERENCE_MAX_BYTES,
    ) -> None:
        super().__init__(db_session)
        self._label_service = label_service
        self._media_service = media_service
        self._inference_server = inference_server
        self._inference_keyframe_stride = inference_keyframe_stride
        self._media_numpy_loader = media_numpy_loader
        self._ome_max_bytes = ome_max_bytes

    @staticmethod
    def _is_frame_index_to_infer(index: int, frame_indexes: list[int], inference_keyframe_stride: int) -> bool:
        return index == 0 or index == len(frame_indexes) - 1 or index % inference_keyframe_stride == 0

    @staticmethod
    def _get_keyframe_position_stride(inference_keyframe_stride: int, range_stride: int) -> int:
        """
        Convert the keyframe stride, expressed as a distance in video frames, into a stride over the
        positions of the requested frames, so that keyframes are never more than
        `inference_keyframe_stride` video frames apart, regardless of the requested range stride.
        """
        return max(1, inference_keyframe_stride // range_stride)

    def _load_frame_range(self, project: Project, video: Video, video_range: VideoRange) -> list[Frame]:
        video_frames: list[Frame] = []

        frame_indexes = list(range(video_range.start_frame, video_range.end_frame + 1, video_range.stride))
        annotated_frames = self._media_service.search_video_frames_by_video_id_and_indexes(
            project=project, video_id=video.id, frame_indexes=frame_indexes
        )
        keyframe_position_stride = self._get_keyframe_position_stride(
            inference_keyframe_stride=self._inference_keyframe_stride, range_stride=video_range.stride
        )
        for idx, frame_index in enumerate(frame_indexes):
            annotated_frame = next((frame for frame in annotated_frames if frame.frame_index == frame_index), None)
            skip = (
                not MediaPredictionService._is_frame_index_to_infer(
                    index=idx, frame_indexes=frame_indexes, inference_keyframe_stride=keyframe_position_stride
                )
                if keyframe_position_stride > 1
                else False
            )
            video_frames.append(Frame(frame_index=frame_index, annotated_frame=annotated_frame, skip=skip))
        return video_frames

    def _load_media(self, project: Project, request: MediaListPredictionRequest) -> LoadedMedia:
        single_media: list[Image | VideoFrame | OmePlane] = []
        video_frames: dict[Video, list[Frame]] = {}
        ome_planes: dict[OmeImage, list[tuple[int, int]]] = {}

        media_ids: list[UUID] = [media_request.media_id for media_request in request.media]
        media_list = self._media_service.get_media_by_ids(project_id=project.id, media_ids=media_ids)
        media_dict: dict[UUID, Media] = {media.id: media for media in media_list}

        for media_request in request.media:
            media = media_dict.get(media_request.media_id, None)
            if media is None:
                raise ResourceNotFoundError(ResourceType.MEDIA, str(media_request.media_id))
            if media_request.plane_range is not None:
                if not isinstance(media, OmeImage):
                    raise ValueError("Plane range can be specified only for OME images.")
                selection = media_request.plane_range
                self._media_service.validate_ome_plane_selection(
                    project.id,
                    media.id,
                    z=selection.z.end if selection.z is not None else 0,
                    t=selection.t.end if selection.t is not None else 0,
                )
                z_indexes, t_indexes = selection.indexes
                ome_planes.setdefault(media, []).extend((z, t) for t in t_indexes for z in z_indexes)
                continue
            if isinstance(media, OmeImage):
                raise ValueError("OME images require a plane_range for predictions.")
            if media_request.range is None:
                if media.type == MediaType.VIDEO:
                    raise VideoRangeError(
                        str(media_request.media_id), "Video cannot be used for predictions, please specify frame range."
                    )
                single_media.append(media)
            else:
                if media.type != MediaType.VIDEO:
                    raise VideoRangeError(str(media_request.media_id), "Frame range can be specified only for videos.")
                video_frames[media] = self._load_frame_range(
                    project=project, video=media, video_range=media_request.range
                )
        return LoadedMedia(single_media=single_media, video_frames=video_frames, ome_planes=ome_planes)

    def _validate_ome_budget(self, project: Project, loaded_media: LoadedMedia) -> None:
        """Reject aggregate OME output allocations before decoding any requested media."""
        parent_counts = {image.id: len(indexes) for image, indexes in loaded_media.ome_planes.items()}
        for media in loaded_media.single_media:
            if isinstance(media, OmePlane):
                parent_counts[media.ome_image_id] = parent_counts.get(media.ome_image_id, 0) + 1
        size = 0
        total_planes = 0
        max_single_plane_bytes = 0
        per_plane_sizes: set[int] = set()
        for parent_id, count in parent_counts.items():
            info = self._media_service.get_ome_image_info(project.id, parent_id)
            plane_bytes = projected_plane_bytes(info, info.channel_projection)
            per_plane_sizes.add(plane_bytes)
            max_single_plane_bytes = max(max_single_plane_bytes, plane_bytes)
            total_planes += count
            size += count * plane_bytes
        if size > self._ome_max_bytes:
            single_bytes = (
                max_single_plane_bytes
                if max_single_plane_bytes > self._ome_max_bytes or len(per_plane_sizes) == 1
                else None
            )
            raise ValueError(
                format_ome_inference_budget_error(
                    required_bytes=size,
                    max_bytes=self._ome_max_bytes,
                    plane_count=total_planes,
                    single_plane_bytes=single_bytes,
                )
            )

    def _convert_to_inference_input(self, project: Project, loaded_media: LoadedMedia) -> list[BatchInferenceInput]:
        inputs: list[BatchInferenceInput] = []
        self._validate_ome_budget(project, loaded_media)

        # Process single media (images and already-saved video frames)
        for single_media in loaded_media.single_media:
            data = self._media_numpy_loader.load_media_binary(project_id=project.id, media=single_media)
            inputs.append(
                BatchInferenceInput(
                    media_id=single_media.id,
                    data=data,
                    z_index=single_media.z_index if isinstance(single_media, OmePlane) else None,
                    t_index=single_media.t_index if isinstance(single_media, OmePlane) else None,
                )
            )

        for image, indexes in loaded_media.ome_planes.items():
            planes = self._media_service.get_plane_binaries(project.id, image, indexes, max_bytes=self._ome_max_bytes)
            inputs.extend(
                BatchInferenceInput(media_id=image.id, data=planes[z, t], z_index=z, t_index=t) for z, t in indexes
            )

        for video in loaded_media.video_frames:
            frames = loaded_media.video_frames[video]
            annotated_frames: list[Frame] = [
                frame for frame in frames if frame.annotated_frame is not None and not frame.skip
            ]
            for frame in annotated_frames:
                binary_data = self._media_numpy_loader.load_media_binary(
                    project_id=project.id,
                    media=frame.annotated_frame,  # pyrefly: ignore[bad-argument-type]
                )
                inputs.append(BatchInferenceInput(media_id=video.id, data=binary_data, frame_index=frame.frame_index))

            not_annotated_frames: list[Frame] = [
                frame for frame in frames if frame.annotated_frame is None and not frame.skip
            ]
            # Batch-extract not-annotated video frames: one video open/close per video
            frame_indexes = [f.frame_index for f in not_annotated_frames]
            extracted = self._media_service.get_frame_binaries(
                project=project, video=video, frame_indexes=frame_indexes
            )
            for frame in not_annotated_frames:
                binary_data = extracted[frame.frame_index]
                inputs.append(BatchInferenceInput(media_id=video.id, data=binary_data, frame_index=frame.frame_index))

        return inputs

    @staticmethod
    def _find_nearest_keyframe_index(frame_index: int, keyframe_indexes: list[int]) -> int:
        """Find the nearest keyframe index for a given frame index using bisect."""
        pos = bisect.bisect_left(keyframe_indexes, frame_index)
        if pos == 0:
            return keyframe_indexes[0]
        if pos == len(keyframe_indexes):
            return keyframe_indexes[-1]
        before = keyframe_indexes[pos - 1]
        after = keyframe_indexes[pos]
        return before if (frame_index - before) <= (after - frame_index) else after

    def _convert_result(
        self, loaded_media: LoadedMedia, inference_result: dict[InferenceResultKey, list[DatasetItemAnnotation]]
    ) -> BatchInferenceResult:
        predictions: list[BatchInferencePrediction] = []
        for single_media in loaded_media.single_media:
            z = single_media.z_index if isinstance(single_media, OmePlane) else None
            t = single_media.t_index if isinstance(single_media, OmePlane) else None
            key = (single_media.id, z, t) if z is not None and t is not None else (single_media.id, None)
            predictions.append(
                BatchInferencePrediction(
                    media=BatchInferenceMedia(id=single_media.id, z_index=z, t_index=t),
                    prediction=inference_result[key],
                )
            )
        for image, indexes in loaded_media.ome_planes.items():
            predictions.extend(
                BatchInferencePrediction(
                    media=BatchInferenceMedia(id=image.id, z_index=z, t_index=t),
                    prediction=inference_result[image.id, z, t],
                )
                for z, t in indexes
            )
        for video in loaded_media.video_frames:
            frames = loaded_media.video_frames[video]
            # Collect keyframe predictions (frames that were inferred)
            keyframe_predictions: dict[int, list[DatasetItemAnnotation]] = {
                frame.frame_index: inference_result[(video.id, frame.frame_index)] for frame in frames if not frame.skip
            }

            # Sorted keyframe indexes for nearest-keyframe lookup
            keyframe_indexes = sorted(keyframe_predictions.keys())

            for frame in frames:
                if not frame.skip:
                    prediction = keyframe_predictions[frame.frame_index]
                else:
                    nearest = self._find_nearest_keyframe_index(frame.frame_index, keyframe_indexes)
                    prediction = keyframe_predictions[nearest]
                predictions.append(
                    BatchInferencePrediction(
                        media=BatchInferenceMedia(id=video.id, frame_index=frame.frame_index), prediction=prediction
                    )
                )

        return BatchInferenceResult(predictions=predictions)

    def predict_media(
        self,
        project: Project,
        request: MediaListPredictionRequest,
        device: DeviceInfo,
    ) -> BatchInferenceResult:
        """
        Perform batch inference for images, registered frames/planes, video ranges or OME Z/T ranges.
        Method loads media metadata and binaries with extracting frames from video if needed and passes
        binaries to the inference service. OME planes use level-zero training projections; every
        requested plane is inferred independently, without video keyframe interpolation.

        Args:
            project: Project object containing project information.
            request: Batch inference request object.
            device: DeviceInfo object containing information about device to run inference on.

        Returns:
            BatchInferenceResult object with list of media prediction results.
        """
        logger.debug("Performing batch inference using model {}", request.model_id)

        loaded_media = self._load_media(project=project, request=request)
        logger.debug(
            "Loaded {} media and {} video frames", len(loaded_media.single_media), len(loaded_media.video_frames)
        )

        inputs = self._convert_to_inference_input(project=project, loaded_media=loaded_media)

        labels = self._label_service.list_all(project_id=project.id)

        result = self._inference_server.infer_batch(
            project_id=project.id,
            model_id=request.model_id,
            model_variant_id=request.model_variant_id,
            device=device,
            labels=labels,
            inputs=inputs,
            confidence_threshold=request.confidence_threshold,
        )
        return self._convert_result(loaded_media=loaded_media, inference_result=result)
