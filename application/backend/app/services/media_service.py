# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import errno
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

import numpy as np
from loguru import logger
from PIL import Image, UnidentifiedImageError
from sqlalchemy.orm import Session

from app.db.schema import MediaDB, OmeImageDB
from app.models import (
    DatasetItem,
    DatasetItemAnnotationStatus,
    Media,
    MediaStorage,
    MediaType,
    Project,
    Video,
    VideoFrame,
)
from app.models.media import (
    CONTAINER_MEDIA_TYPES,
    ImageFormat,
    MediaAdapter,
    MediaAnnotationStatistics,
    MediaAnnotationStatus,
    MediaSortBy,
    OmeImage,
    OmeImageAnnotationStatus,
    OmePlane,
    SortDirection,
    VideoAnnotationStatus,
    VideoFormat,
)
from app.models.ome import OmeImageMetadata
from app.repositories import DatasetViewRepository, MediaRepository
from app.repositories.ome_image_repo import OmeImageRepository
from app.services.ome import (
    ChannelProjectionStrategy,
    MetadataRgbChannelProjectionStrategy,
    OmeReaderRegistry,
    OmeRenderCache,
    UnsupportedOmeStorageError,
)
from app.services.ome.ingest import (
    OmeMediaTooLargeError,
    check_storage_space,
    copy_ome_file,
    create_ingest_thumbnail,
    extract_ome_archive,
    ome_payload_size,
)
from app.services.ome.projection import format_ome_inference_budget_error, iter_projected_regions, projected_plane_bytes
from app.services.video import VideoService
from app.settings import DEFAULT_OME_INFERENCE_MAX_BYTES
from app.utils.images import convert_to_jpeg_compatible, crop_to_thumbnail
from app.utils.media_storage_ops import (
    delete_media_storage,
    discard_media_storage,
    media_storage_size,
    move_media_storage,
)

from .base import BaseSessionManagedService, InvalidImageError, ResourceNotFoundError, ResourceType

DEFAULT_THUMBNAIL_SIZE = 256

VIDEO_WRITE_CHUNK_SIZE = 100 * 1024 * 1024  # 100 MB


@dataclass(frozen=True)
class MediaFilters:
    limit: int = 20
    offset: int = 0
    start_date: datetime | None = None
    end_date: datetime | None = None
    annotation_status: DatasetItemAnnotationStatus | None = None
    label_ids: list[UUID] | None = None
    subsets: list[str] | None = None
    sort_by: MediaSortBy = MediaSortBy.UPLOAD_DATE
    sort_direction: SortDirection = SortDirection.DESC


@dataclass(frozen=True)
class ImageMetadata:
    project_id: UUID
    name: str
    image_format: ImageFormat
    # A Path is moved (not copied) into the dataset: use it for files that are no longer needed at their location
    data: Image.Image | np.ndarray | BinaryIO | BytesIO | Path
    media_type: MediaType = MediaType.IMAGE
    source_id: UUID | None = None
    video_id: UUID | None = None
    frame_idx: int | None = None

    def __post_init__(self) -> None:
        if self.media_type == MediaType.VIDEO_FRAME:
            if self.video_id is None:
                raise ValueError("video_id must be provided when media_type is VIDEO_FRAME")
            if self.frame_idx is None:
                raise ValueError("frame_idx must be provided when media_type is VIDEO_FRAME")


def to_media_with_annotation_status(repo: MediaRepository, media_dbs: Sequence[MediaDB]) -> list[Media]:
    """Convert media rows to domain media, including their annotation status and OME dimensions.

    Args:
        repo: Media repository of the project the media belong to.
        media_dbs: Media rows to convert.

    Returns:
        The domain media, in the same order as ``media_dbs``.
    """
    annotated_media_ids = repo.list_annotated_media_ids(
        [m.id for m in media_dbs if m.type not in CONTAINER_MEDIA_TYPES]
    )
    annotated_frame_counts = repo.count_annotated_video_frames_by_video_ids(
        [m.id for m in media_dbs if m.type in CONTAINER_MEDIA_TYPES]
    )
    ome_image_ids = [m.id for m in media_dbs if m.type == MediaType.OME_IMAGE]
    ome_summaries = (
        OmeImageRepository(repo.project_id, repo.db).get_summary_by_media_ids(ome_image_ids) if ome_image_ids else {}
    )
    media_list: list[Media] = []
    for media_db in media_dbs:
        media = MediaAdapter.validate_python(media_db)
        if isinstance(media, Video):
            update: dict[str, object] = {
                "annotation_status": VideoAnnotationStatus(
                    annotated_video_frames=annotated_frame_counts.get(media_db.id, 0)
                )
            }
        elif isinstance(media, OmeImage):
            update = {
                "annotation_status": OmeImageAnnotationStatus(
                    annotated_ome_planes=annotated_frame_counts.get(media_db.id, 0)
                )
            }
            if media_db.id in ome_summaries:
                summary = ome_summaries[media_db.id]
                update.update(
                    {
                        "size_z": summary.size_z,
                        "size_c": summary.size_c,
                        "size_t": summary.size_t,
                        "is_multi_file": summary.is_multi_file,
                    }
                )
        else:
            update = {"annotation_status": MediaAnnotationStatus(has_annotations=media_db.id in annotated_media_ids)}
        media_list.append(media.model_copy(update=update))
    return media_list


class MediaService(BaseSessionManagedService):
    def __init__(
        self,
        data_dir: Path,
        video_service: VideoService | None = None,
        db_session: Session | None = None,
        *,
        channel_projection_strategy: ChannelProjectionStrategy | None = None,
        ome_render_cache: OmeRenderCache | None = None,
        ome_max_segment_bytes: int | None = None,
    ) -> None:
        super().__init__(db_session)
        self.projects_dir = data_dir / "projects"
        self._video_service = video_service
        self._ome_render_cache = ome_render_cache
        self._ome_max_segment_bytes = ome_max_segment_bytes
        self._channel_projection_strategy: ChannelProjectionStrategy = (
            channel_projection_strategy
            if channel_projection_strategy is not None
            else MetadataRgbChannelProjectionStrategy()
        )

    @property
    def ome_max_segment_bytes(self) -> int | None:
        """Configured OME-TIFF segment size limit, or ``None`` for reader defaults."""
        return self._ome_max_segment_bytes

    def _get_video_service(self) -> VideoService:
        if self._video_service is None:
            # FIXME: direct instance as a tmp workaround to avoid sending non-pickable objects between process
            #  boundaries in the current job execution implementation.
            #  Should be refactored with a proper DI in lifecycle.py.
            self._video_service = VideoService()
        return self._video_service

    @staticmethod
    def _read_image_from_ndarray(data: np.ndarray) -> Image.Image:
        # Pillow does not support multi-channel uint16 arrays (e.g. 16-bit RGB from datumaro).
        # Such arrays are always grayscale duplicated across channels - collapse to single channel.
        if data.dtype == np.uint16 and data.ndim == 3 and data.shape[-1] in (1, 3, 4):
            if data.shape[-1] == 1 or (
                np.array_equal(data[:, :, 0], data[:, :, 1]) and np.array_equal(data[:, :, 0], data[:, :, 2])
            ):
                data = data[:, :, 0]
            else:
                raise InvalidImageError(
                    "Unsupported 16-bit multi-channel image array. Expected duplicated grayscale channels."
                )
        return Image.fromarray(data)

    @staticmethod
    def _read_image_from_binary(data: BinaryIO | BytesIO) -> Image.Image:
        data.seek(0)
        try:
            return Image.open(data)
        except UnidentifiedImageError:
            raise InvalidImageError

    @staticmethod
    def _read_image_from_path(path: Path) -> Image.Image:
        try:
            with Image.open(path) as image:
                image.load()
                # Detach the image from the file, so that the file can be moved (even on Windows)
                return image.copy()
        except (UnidentifiedImageError, OSError) as error:
            raise InvalidImageError from error

    @staticmethod
    def _generate_and_save_thumbnail(image: Image.Image, path: Path) -> None:
        try:
            thumbnail_image = crop_to_thumbnail(
                image=image, target_width=DEFAULT_THUMBNAIL_SIZE, target_height=DEFAULT_THUMBNAIL_SIZE
            )
            thumbnail_image = convert_to_jpeg_compatible(thumbnail_image)
            thumbnail_image.save(path)
        except Exception:
            logger.exception("Failed to generate thumbnail image")

    @staticmethod
    def _discard_thumbnail(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Could not remove failed media thumbnail {}", path)

    @staticmethod
    def _copy_binary(data: BinaryIO | BytesIO, path: Path, chunk_size: int = 1024 * 1024) -> None:
        data.seek(0)
        with path.open("wb") as output:
            while chunk := data.read(chunk_size):
                output.write(chunk)

    def create_image(
        self,
        metadata: ImageMetadata,
    ) -> Media:
        """Creates a new media (image)"""
        media_id = uuid4()
        original_binary: BinaryIO | BytesIO | None = None
        source_storage: MediaStorage | None = None
        match metadata.data:
            case Image.Image():
                image = metadata.data
            case np.ndarray():
                image = self._read_image_from_ndarray(metadata.data)
            case Path():
                source_storage = MediaStorage(root=metadata.data)
                image = self._read_image_from_path(source_storage.root)
            case _:
                original_binary = metadata.data
                image = self._read_image_from_binary(metadata.data)

        dataset_dir = self.projects_dir / f"{metadata.project_id}/dataset"
        dataset_dir.mkdir(parents=True, exist_ok=True)
        target_storage = MediaStorage(root=dataset_dir / f"{media_id}.{metadata.image_format}")
        binary_path = target_storage.root
        thumbnail_path = dataset_dir / f"{media_id}-thumb.jpg"

        if source_storage is not None:
            move_media_storage(source_storage, target_storage)
        elif original_binary is not None:
            self._copy_binary(original_binary, binary_path)
        else:
            try:
                image.save(binary_path, exif=image.getexif())
            except RuntimeError:
                logger.warning(
                    "Failed to save image with EXIF data ({}), saving without EXIF.",
                    metadata.name,
                )
                image.save(binary_path)

        try:
            MediaService._generate_and_save_thumbnail(image, thumbnail_path)

            media = MediaDB(
                id=str(media_id),
                project_id=str(metadata.project_id),
                type=metadata.media_type,
                name=metadata.name,
                format=str(metadata.image_format),
                width=image.width,
                height=image.height,
                size=media_storage_size(target_storage),
                source_id=str(metadata.source_id) if metadata.source_id is not None else None,
                parent_id=str(metadata.video_id) if metadata.video_id is not None else None,
                frame_index=metadata.frame_idx,
            )

            repo = MediaRepository(project_id=str(metadata.project_id), db=self.db_session)
            db_media = repo.save(media)
        except Exception as e:
            MediaService._discard_thumbnail(thumbnail_path)
            discard_media_storage(target_storage, source_storage)
            raise e
        return MediaAdapter.validate_python(db_media)

    def create_video(
        self,
        project_id: UUID,
        name: str,
        video_format: VideoFormat,
        data: BinaryIO | Path,
        source_id: UUID | None = None,
    ) -> Media:
        """
        Creates a new media (video).

        If `data` is a Path, the file is moved (not copied) into the dataset; it is moved back on failure.
        """
        media_id = uuid4()

        dataset_dir = self.projects_dir / f"{project_id}/dataset"
        dataset_dir.mkdir(parents=True, exist_ok=True)
        target_storage = MediaStorage(root=dataset_dir / f"{media_id}.{video_format}")
        binary_path = target_storage.root
        thumbnail_path = dataset_dir / f"{media_id}-thumb.jpg"

        source_storage: MediaStorage | None = None
        if isinstance(data, Path):
            source_storage = MediaStorage(root=data)
            move_media_storage(source_storage, target_storage)
        else:
            self._copy_binary(data, binary_path, VIDEO_WRITE_CHUNK_SIZE)

        try:
            video_metadata = self._get_video_service().get_video_metadata(video_path=binary_path)
            media = MediaDB(
                id=str(media_id),
                project_id=str(project_id),
                type=MediaType.VIDEO,
                name=name,
                format=str(video_format),
                width=video_metadata.width,
                height=video_metadata.height,
                frame_count=video_metadata.frame_count,
                fps=video_metadata.fps,
                size=media_storage_size(target_storage),
                source_id=str(source_id) if source_id is not None else None,
            )

            video_frame = self._get_frame_binary_from_video_file(
                video_path=binary_path, frame_index=video_metadata.frame_count // 2
            )
            MediaService._generate_and_save_thumbnail(image=video_frame, path=thumbnail_path)

            repo = MediaRepository(project_id=str(project_id), db=self.db_session)
            db_media = repo.save(media)
        except Exception as e:
            # Release any cached handle on the video, otherwise it cannot be moved/deleted on Windows
            self._get_video_service().release(binary_path)
            MediaService._discard_thumbnail(thumbnail_path)
            discard_media_storage(target_storage, source_storage)
            raise e
        return MediaAdapter.validate_python(db_media)

    @staticmethod
    def _validate_ome_ingest_format(image_format: ImageFormat | None, archive: bool) -> str | None:
        if image_format is None:
            if not archive:
                raise InvalidImageError("Expected an OME-TIFF or OME-Zarr image format.")
            return None
        if image_format not in (ImageFormat.OME_TIF, ImageFormat.OME_TIFF, ImageFormat.OME_ZARR):
            raise InvalidImageError("Expected an OME-TIFF or OME-Zarr image format.")
        if image_format == ImageFormat.OME_ZARR and not archive:
            raise InvalidImageError("OME-Zarr images must be uploaded as a ZIP archive.")
        return "ome_zarr" if image_format == ImageFormat.OME_ZARR else "ome_tiff"

    def create_ome_image(
        self,
        project_id: UUID,
        name: str,
        image_format: ImageFormat | None,
        data: BinaryIO | Path,
        *,
        max_size: int,
        archive: bool = False,
    ) -> OmeImage:
        """Ingest OME pixels and structure atomically, restoring moved uploads on failure."""
        expected_container = self._validate_ome_ingest_format(image_format, archive)
        media_id = uuid4()
        dataset_dir = self.projects_dir / str(project_id) / "dataset"
        dataset_dir.mkdir(parents=True, exist_ok=True)
        size = ome_payload_size(data)
        if size > max_size:
            raise OmeMediaTooLargeError(f"OME image exceeds the maximum size of {max_size} bytes.")
        check_storage_space(dataset_dir, size, source=data if isinstance(data, Path) else None)
        target = MediaStorage(
            root=dataset_dir / (str(media_id) if archive else f"{media_id}.{image_format}"),
            entrypoint=Path(".") if archive else None,
        )
        thumbnail_path = dataset_dir / f"{media_id}-thumb.jpg"
        source = MediaStorage(root=data) if isinstance(data, Path) and not archive else None
        registry = OmeReaderRegistry(max_segment_bytes=self._ome_max_segment_bytes)
        moved = False
        try:
            if archive:
                target = extract_ome_archive(data, target.root, max_size, registry, expected_format=image_format)
            elif isinstance(data, Path):
                move_media_storage(MediaStorage(root=data), target)
                moved = True
            else:
                copy_ome_file(data, target.root, max_size)
            with registry.get_reader(target).open(target) as handle:
                info = handle.info
                if expected_container is not None and info.container_format != expected_container:
                    raise InvalidImageError(
                        f"Uploaded payload container format ({info.container_format}) "
                        f"does not match requested format ({image_format})."
                    )
                resolved_format = image_format or (
                    ImageFormat.OME_ZARR if info.container_format == "ome_zarr" else ImageFormat.OME_TIFF
                )
                projection = self._channel_projection_strategy.compute(info)
                thumbnail = create_ingest_thumbnail(handle, projection)
            thumbnail = self._crop_image_to_thumbnail(thumbnail)
            thumbnail.save(thumbnail_path, format="JPEG")
            db_media = MediaRepository(str(project_id), self.db_session).save(
                MediaDB(
                    id=str(media_id),
                    project_id=str(project_id),
                    type=MediaType.OME_IMAGE,
                    name=name,
                    format=str(resolved_format),
                    width=info.size_x,
                    height=info.size_y,
                    size=media_storage_size(target),
                )
            )
            OmeImageRepository(str(project_id), self.db_session).save(
                OmeImageDB(
                    media_id=str(media_id),
                    **info.model_dump(mode="json"),
                    channel_projection=projection.model_dump(mode="json"),
                    entrypoint=target.entrypoint.as_posix() if target.entrypoint is not None else None,
                    files=(
                        sorted(
                            path.relative_to(target.root).as_posix()
                            for path in target.root.rglob("*")
                            if path.is_file()
                        )
                        if target.is_directory
                        else []
                    ),
                )
            )
            return OmeImage.model_validate(db_media, from_attributes=True).model_copy(
                update={
                    "size_z": info.size_z,
                    "size_c": info.size_c,
                    "size_t": info.size_t,
                    "is_multi_file": target.is_directory,
                }
            )
        except BaseException as error:
            thumbnail_path.unlink(missing_ok=True)
            if target.root.exists():
                discard_media_storage(target, source if moved else None)
            if isinstance(error, UnsupportedOmeStorageError):
                raise InvalidImageError("The uploaded file is not a valid OME-TIFF or OME-Zarr image.") from error
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                raise OmeMediaTooLargeError("Insufficient storage space for the OME image.") from error
            raise

    def get_ome_image_info(
        self, project_id: UUID, media_id: UUID, *, include_raw_metadata: bool = False
    ) -> OmeImageMetadata:
        """Get immutable OME structure and training projection for a project's container."""
        _, info = self._get_ome_image(project_id, media_id, include_raw_metadata=include_raw_metadata)
        return info

    def get_ome_render_source(self, project_id: UUID, media_id: UUID) -> tuple[OmeImageMetadata, MediaStorage]:
        """Resolve the metadata and payload location without loading gallery annotation statistics."""
        media, info = self._get_ome_image(project_id, media_id)
        return info, self._media_storage(project_id, media, info.entrypoint)

    def _get_ome_image(
        self, project_id: UUID, media_id: UUID, *, include_raw_metadata: bool = False
    ) -> tuple[MediaDB, OmeImageMetadata]:
        media = MediaRepository(str(project_id), self.db_session).get_by_id(str(media_id))
        if media is None:
            raise ResourceNotFoundError(ResourceType.MEDIA, str(media_id))
        if media.type != MediaType.OME_IMAGE:
            raise ValueError("Media is not an OME image.")
        row = OmeImageRepository(str(project_id), self.db_session).get_by_id(
            str(media_id), include_raw_metadata=include_raw_metadata
        )
        if row is None:
            raise ResourceNotFoundError(ResourceType.MEDIA, str(media_id), "OME image metadata was not found.")
        info = OmeImageMetadata.model_validate(
            {
                "size_x": row.size_x,
                "size_y": row.size_y,
                "size_z": row.size_z,
                "size_c": row.size_c,
                "size_t": row.size_t,
                "dimension_order": row.dimension_order,
                "pixel_type": row.pixel_type,
                "container_format": row.container_format,
                "series_index": row.series_index,
                "is_big_tiff": row.is_big_tiff,
                "channels": row.channels,
                "pyramid_levels": row.pyramid_levels,
                "raw_metadata": row.raw_metadata if include_raw_metadata else None,
                "channel_projection": row.channel_projection,
                "entrypoint": row.entrypoint,
                "files": row.files,
            }
        )
        return media, info

    def discard_ome_image(self, project_id: UUID, media_id: UUID, storage: MediaStorage, upload_path: Path) -> None:
        """Undo filesystem ingest after the caller rolls back a failed database commit."""
        self.get_media_thumbnail_path_by_id(project_id, media_id).unlink(missing_ok=True)
        discard_media_storage(storage, None if storage.is_directory else MediaStorage(root=upload_path))

    def validate_ome_plane_selection(
        self, project_id: UUID, media_id: UUID, *, z: int | None, t: int | None
    ) -> OmeImageMetadata:
        """Validate any supplied coordinates against the immutable container dimensions."""
        info = self.get_ome_image_info(project_id, media_id)
        if (z is not None and not 0 <= z < info.size_z) or (t is not None and not 0 <= t < info.size_t):
            raise ValueError("OME z or t selection is out of range.")
        return info

    def get_ome_plane(self, project_id: UUID, media_id: UUID, *, z: int, t: int) -> OmePlane | None:
        """Resolve a registered plane without creating rows or materializing pixels."""
        self.validate_ome_plane_selection(project_id, media_id, z=z, t=t)
        repo = MediaRepository(str(project_id), self.db_session)
        row = repo.get_ome_plane(str(media_id), z, t)
        return OmePlane.model_validate(row) if row is not None else None

    def create_ome_plane(self, project_id: UUID, media_id: UUID, *, z: int, t: int) -> OmePlane:
        """Idempotently register plane metadata; its pixels remain in the parent container."""
        info = self.validate_ome_plane_selection(project_id, media_id, z=z, t=t)
        image = self.get_media_by_id(project_id, media_id)
        repo = MediaRepository(str(project_id), self.db_session)
        row = repo.create_ome_plane(
            MediaDB(
                id=str(uuid4()),
                project_id=str(project_id),
                type=MediaType.OME_PLANE,
                name=f"{image.name}_z{z}_t{t}",
                format=ImageFormat.PNG,
                width=info.size_x,
                height=info.size_y,
                size=0,
                source_id=image.source_id,
                parent_id=str(media_id),
                z_index=z,
                t_index=t,
            )
        )
        return OmePlane.model_validate(row)

    def list_annotated_ome_planes(
        self,
        project_id: UUID,
        media_id: UUID,
        *,
        z: int | None = None,
        t: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[tuple[DatasetItem, OmePlane]], int]:
        """Return annotated planes in T-major, Z-minor order and their filtered count."""
        self.validate_ome_plane_selection(project_id, media_id, z=z, t=t)
        if limit < 1 or offset < 0:
            raise ValueError("Plane pagination requires a positive limit and non-negative offset.")
        repo = MediaRepository(str(project_id), self.db_session)
        rows, total = repo.list_annotated_ome_planes(str(media_id), z=z, t=t, limit=limit, offset=offset)
        return [(DatasetItem.model_validate(item), OmePlane.model_validate(plane)) for item, plane in rows], total

    def count_media(
        self,
        project: Project,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        annotation_status: DatasetItemAnnotationStatus | None = None,
        label_ids: list[UUID] | None = None,
        subsets: list[str] | None = None,
        exclude_types: list[MediaType] | None = None,
    ) -> int:
        """Get number of available media (within date range if specified)"""
        repo = MediaRepository(project_id=str(project.id), db=self.db_session)
        label_ids_str = [str(label_id) for label_id in label_ids] if label_ids else None
        return repo.count(
            start_date=start_date,
            end_date=end_date,
            annotation_status=annotation_status,
            label_ids=label_ids_str,
            subsets=subsets,
            exclude_types=exclude_types,
        )

    def list_media(
        self,
        project_id: UUID,
        filters: MediaFilters | None = None,
        exclude_types: list[MediaType] | None = None,
    ) -> list[Media]:
        """Get information about available media"""
        if filters is None:
            filters = MediaFilters()
        repo = MediaRepository(project_id=str(project_id), db=self.db_session)
        label_ids_str = [str(label_id) for label_id in filters.label_ids] if filters.label_ids else None
        media_dbs = repo.list_items(
            limit=filters.limit,
            offset=filters.offset,
            start_date=filters.start_date,
            end_date=filters.end_date,
            annotation_status=filters.annotation_status,
            label_ids=label_ids_str,
            subsets=filters.subsets,
            exclude_types=exclude_types,
            sort_by=filters.sort_by,
            sort_direction=filters.sort_direction,
        )
        return to_media_with_annotation_status(repo, media_dbs)

    def list_media_ids(
        self,
        project_id: UUID,
        filters: MediaFilters | None = None,
        exclude_types: list[MediaType] | None = None,
    ) -> tuple[tuple[UUID, MediaType], ...]:
        """Get the id and type of every media matching the given filters, without loading full media rows"""
        if filters is None:
            filters = MediaFilters()
        repo = MediaRepository(project_id=str(project_id), db=self.db_session)
        label_ids_str = [str(label_id) for label_id in filters.label_ids] if filters.label_ids else None
        media_id_rows = repo.list_item_ids(
            start_date=filters.start_date,
            end_date=filters.end_date,
            annotation_status=filters.annotation_status,
            label_ids=label_ids_str,
            subsets=filters.subsets,
            exclude_types=exclude_types,
        )
        return tuple((UUID(media_id), MediaType(media_type)) for media_id, media_type in media_id_rows)

    def get_media_by_id(self, project_id: UUID, media_id: UUID) -> Media:
        """Get a media by its ID"""
        repo = MediaRepository(project_id=str(project_id), db=self.db_session)
        db_media = repo.get_by_id(str(media_id))
        if not db_media:
            raise ResourceNotFoundError(ResourceType.MEDIA, str(media_id))
        return to_media_with_annotation_status(repo, [db_media])[0]

    def get_media_annotation_statistics(self, project_id: UUID, media: Media) -> MediaAnnotationStatistics:
        """Aggregate annotation and unique label counts for a media item or container."""
        repo = MediaRepository(project_id=str(project_id), db=self.db_session)
        annotation_count, unique_label_count = repo.get_annotation_statistics(
            str(media.id),
            is_container=media.type in CONTAINER_MEDIA_TYPES,
        )
        return MediaAnnotationStatistics(
            annotation_count=annotation_count,
            unique_label_count=unique_label_count,
        )

    def get_media_by_ids(self, project_id: UUID, media_ids: list[UUID]) -> list[Media]:
        """Get a media list by its IDs"""
        repo = MediaRepository(project_id=str(project_id), db=self.db_session)
        db_media_list = repo.get_by_ids([str(media_id) for media_id in media_ids])
        ome_image_ids = [m.id for m in db_media_list if m.type == MediaType.OME_IMAGE]
        ome_summaries = (
            OmeImageRepository(str(project_id), self.db_session).get_summary_by_media_ids(ome_image_ids)
            if ome_image_ids
            else {}
        )
        result = []
        for media_id in media_ids:
            db_media = next((m for m in db_media_list if m.id == str(media_id)), None)
            if not db_media:
                raise ResourceNotFoundError(ResourceType.MEDIA, str(media_id))
            media = MediaAdapter.validate_python(db_media)
            if isinstance(media, OmeImage) and db_media.id in ome_summaries:
                summary = ome_summaries[db_media.id]
                media = media.model_copy(
                    update={
                        "size_z": summary.size_z,
                        "size_c": summary.size_c,
                        "size_t": summary.size_t,
                        "is_multi_file": summary.is_multi_file,
                    }
                )
            result.append(media)
        return result

    def get_media_binary_path(self, project_id: UUID, media: MediaDB | Media) -> Path:
        storage = self.get_media_storage(project_id=project_id, media=media)
        if storage.is_directory:
            raise ValueError(f"Media {media.id} is directory-backed and has no single binary path.")
        return storage.root

    def get_media_storage(self, project_id: UUID, media: MediaDB | Media) -> MediaStorage:
        """Get where a media payload lives on disk."""
        entrypoint = None
        if media.type == MediaType.OME_IMAGE:
            info = OmeImageRepository(str(project_id), self.db_session).get_by_id(str(media.id))
            if info is None:
                raise ResourceNotFoundError(ResourceType.MEDIA, str(media.id), "OME image metadata was not found.")
            entrypoint = info.entrypoint
        return self._media_storage(project_id, media, entrypoint)

    def _media_storage(self, project_id: UUID, media: MediaDB | Media, entrypoint: str | None) -> MediaStorage:
        dataset_dir = self.projects_dir / f"{project_id}/dataset"
        if entrypoint is not None:
            return MediaStorage(root=dataset_dir / str(media.id), entrypoint=Path(entrypoint))
        return MediaStorage(root=dataset_dir / f"{media.id}.{media.format}")

    def get_media_binary_path_by_id(self, project_id: UUID, media_id: UUID) -> Path:
        """Get a media binary content by its ID"""
        media = self.get_media_by_id(project_id=project_id, media_id=media_id)
        return self.get_media_binary_path(project_id=project_id, media=media)

    def get_media_thumbnail_path(self, project: Project, media: MediaDB | Media) -> Path:
        """Get a media thumbnail binary content"""
        return self.get_media_thumbnail_path_by_id(project_id=project.id, media_id=media.id)

    def get_media_thumbnail_path_by_id(self, project_id: UUID, media_id: UUID | str) -> Path:
        """Get a media thumbnail binary content"""
        return self.projects_dir / f"{project_id}/dataset/{media_id}-thumb.jpg"

    @staticmethod
    def _crop_image_to_thumbnail(image: Image.Image) -> Image.Image:
        """Regenerate an image thumbnail by its path"""
        thumbnail = crop_to_thumbnail(
            image=image, target_width=DEFAULT_THUMBNAIL_SIZE, target_height=DEFAULT_THUMBNAIL_SIZE
        )
        return convert_to_jpeg_compatible(thumbnail)

    def delete_media(self, project: Project, media_id: UUID) -> None:
        """Delete a media by its ID"""
        media = self.get_media_by_id(project_id=project.id, media_id=media_id)
        repo = MediaRepository(project_id=str(project.id), db=self.db_session)

        if isinstance(media, OmePlane):
            view_repo = DatasetViewRepository(project_id=str(project.id), db=self.db_session)
            view_repo.touch_views_containing_media(str(media.id))
            repo.delete(obj_id=str(media.id))
            return

        storage = self.get_media_storage(project_id=project.id, media=media)
        binary_path = storage.effective_path
        if media.type == MediaType.VIDEO:
            self._get_video_service().release(binary_path)
        elif media.type == MediaType.OME_IMAGE and self._ome_render_cache is not None:
            self._ome_render_cache.release(media_id=media.id, storage=storage)
        try:
            delete_media_storage(storage)
        except FileNotFoundError:
            logger.warning("Media {} binary was not found during deletion", media_id)
        thumbnail_path = self.get_media_thumbnail_path(project=project, media=media)
        try:
            os.remove(thumbnail_path)
        except FileNotFoundError:
            logger.warning("Media {} thumbnail was not found during deletion", media_id)

        view_repo = DatasetViewRepository(project_id=str(project.id), db=self.db_session)
        view_repo.touch_views_containing_media(str(media.id))
        repo.delete(obj_id=str(media.id))

    def get_frame_binary(self, project_id: UUID, video: Video, frame_index: int) -> Image.Image:
        video_path = self.get_media_binary_path(project_id=project_id, media=video)
        return self._get_frame_binary_from_video_file(video_path=video_path, frame_index=frame_index)

    def get_frame_binaries(self, project: Project, video: Video, frame_indexes: list[int]) -> dict[int, np.ndarray]:
        """
        Extract multiple frames from a video in a single pass.

        Args:
            project: Project containing the video.
            video: Video to extract frames from.
            frame_indexes: List of frame indexes to extract.

        Returns:
            Dictionary mapping frame index to numpy array (RGB format).
        """
        video_path = self.get_media_binary_path(project_id=project.id, media=video)
        return self._get_video_service().extract_video_frames(video_path=video_path, frame_indexes=frame_indexes)

    def get_plane_binaries(
        self,
        project_id: UUID,
        image: OmeImage,
        plane_indexes: list[tuple[int, int]],
        *,
        max_bytes: int = DEFAULT_OME_INFERENCE_MAX_BYTES,
    ) -> dict[tuple[int, int], np.ndarray]:
        """Load level-zero OME planes with their immutable training projection, without PNGs or database writes.

        Args:
            project_id: Project containing the OME image.
            image: Source container.
            plane_indexes: Requested (z, t) coordinates.
            max_bytes: Maximum total projected output bytes; excludes decoder and model memory.

        Returns:
            HWC uint8 RGB or single-channel arrays keyed by (z, t).

        Raises:
            ValueError: If coordinates or the output budget are invalid.
            ResourceNotFoundError: If the source payload is missing.
            InvalidImageError: If the source cannot be decoded or projected.
        """
        info = self.get_ome_image_info(project_id, image.id)
        indexes = list(dict.fromkeys(plane_indexes))
        if any(not 0 <= z < info.size_z or not 0 <= t < info.size_t for z, t in indexes):
            raise ValueError("OME z or t selection is out of range.")
        plane_bytes = projected_plane_bytes(info, info.channel_projection)
        size = plane_bytes * len(indexes)
        if max_bytes < 1 or size > max_bytes:
            raise ValueError(
                format_ome_inference_budget_error(
                    required_bytes=size,
                    max_bytes=max_bytes,
                    plane_count=len(indexes),
                    single_plane_bytes=plane_bytes if indexes else None,
                )
            )
        if not indexes:
            return {}
        storage = self.get_media_storage(project_id, image)
        if not storage.effective_path.is_file():
            raise ResourceNotFoundError(ResourceType.MEDIA, str(image.id), "OME image payload was not found.")
        result: dict[tuple[int, int], np.ndarray] = {}
        try:
            with (
                OmeReaderRegistry(max_segment_bytes=self._ome_max_segment_bytes)
                .get_reader(storage)
                .open(storage, series=info.series_index) as handle
            ):
                for z, t in indexes:
                    components = 3 if info.channel_projection.mode == "rgb" else 1
                    output = np.empty((info.size_y, info.size_x, components), dtype=np.uint8)
                    for region, pixels in iter_projected_regions(handle, info, info.channel_projection, z=z, t=t):
                        output[region.y : region.y + region.height, region.x : region.x + region.width] = pixels
                    result[z, t] = output
        except UnsupportedOmeStorageError as error:
            raise InvalidImageError("The OME image payload is no longer readable.") from error
        return result

    def get_frame_thumbnail(self, project: Project, video: Video, frame_index: int) -> Image.Image:
        video_frame = self.get_frame_binary(project_id=project.id, video=video, frame_index=frame_index)
        return MediaService._crop_image_to_thumbnail(video_frame)

    def _get_frame_binary_from_video_file(self, video_path: Path, frame_index: int) -> Image.Image:
        video_frame_numpy = self._get_video_service().extract_video_frame(
            video_path=video_path, frame_index=frame_index
        )
        return MediaService._read_image_from_ndarray(video_frame_numpy)

    def save_video_frame(
        self, project: Project, video: Video, frame_index: int, frame_image: Image.Image
    ) -> VideoFrame:
        """Saves video frame with specified video ID and frame_index"""
        media_id = uuid4()
        format = ImageFormat.JPG

        dataset_dir = self.projects_dir / f"{project.id}/dataset"
        video_frame_path = dataset_dir / f"{media_id}.{format}"

        frame_image.save(video_frame_path)

        try:
            MediaService._generate_and_save_thumbnail(image=frame_image, path=dataset_dir / f"{media_id}-thumb.jpg")

            db_video_frame = MediaDB(
                id=str(media_id),
                project_id=str(project.id),
                type=MediaType.VIDEO_FRAME,
                name=f"{video.name}_frame_{frame_index}",
                format=str(format),
                width=frame_image.width,
                height=frame_image.height,
                parent_id=str(video.id),
                frame_index=frame_index,
                size=os.path.getsize(video_frame_path),
                source_id=None,
            )

            repo = MediaRepository(project_id=str(project.id), db=self.db_session)
            db_video_frame = repo.save(db_video_frame)
        except Exception as e:
            video_frame_path.unlink(missing_ok=True)
            raise e
        return VideoFrame.model_validate(db_video_frame, from_attributes=True)

    def get_video_frame_by_video_id_and_index(
        self, project: Project, video_id: UUID, frame_index: int
    ) -> VideoFrame | None:
        """
        Returns annotated video frame by video ID and frame index.

        Args:
            project: Project
            video_id: Video identifier
            frame_index: Frame index

        Returns:
            Video frame data if such frame has been annotated, None otherwise.
        """
        repo = MediaRepository(project_id=str(project.id), db=self.db_session)
        db_media = repo.get_video_frame_by_video_id_and_index(video_id=str(video_id), frame_index=frame_index)
        return VideoFrame.model_validate(db_media, from_attributes=True) if db_media else None

    def search_video_frames_by_video_id_and_indexes(
        self, project: Project, video_id: UUID, frame_indexes: list[int]
    ) -> list[VideoFrame]:
        """
        Search annotated video frames by video ID and frame indexes list.
        If certain frame index is not found, then it will be missing in the resulting list.

        Args:
            project: Project
            video_id: Video identifier
            frame_indexes: Frame indexes list

        Returns:
            Video frames data
        """
        repo = MediaRepository(project_id=str(project.id), db=self.db_session)
        db_media_list = repo.search_video_frames_by_video_id_and_indexes(
            video_id=str(video_id), frame_indexes=frame_indexes
        )
        return [VideoFrame.model_validate(db_media, from_attributes=True) for db_media in db_media_list]

    def list_annotated_video_frames_by_video_id(
        self, project: Project, video_id: UUID, frame_index_from: int = 0, frame_index_to: int = 10
    ) -> list[tuple[DatasetItem, VideoFrame]]:
        """
        Returns all annotated video frames falling into the specified frame index range.

        Args:
            project: Project
            video_id: Video identifier
            frame_index_from: Frame index range start, default is 0
            frame_index_to: Frame index range end, default is 10

        Returns:
            Annotated video frames list with corresponding dataset items.
        """
        repo = MediaRepository(project_id=str(project.id), db=self.db_session)
        db_media_list = repo.list_annotated_video_frames_by_video_id(
            video_id=str(video_id), frame_index_from=frame_index_from, frame_index_to=frame_index_to
        )
        return [
            (DatasetItem.model_validate(db_dataset_item), VideoFrame.model_validate(db_media, from_attributes=True))
            for (db_dataset_item, db_media) in db_media_list
        ]
