# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image as PILImage

from app.models.media import Image, ImageFormat, MediaType, Video, VideoFormat
from app.services.media_service import ImageMetadata, MediaService


class TestMediaServiceFailureCleanup:
    @pytest.mark.parametrize("from_path", [False, True])
    def test_create_image_cleans_up_thumbnail_on_save_failure(self, tmp_path, from_path):
        project_id = uuid4()
        dataset_dir = tmp_path / "projects" / str(project_id) / "dataset"
        source_path = tmp_path / "upload.png"
        original_bytes = b""
        if from_path:
            PILImage.new("RGB", (8, 8)).save(source_path)
            original_bytes = source_path.read_bytes()
            data = source_path
        else:
            data = np.zeros((8, 8, 3), dtype=np.uint8)
        service = MediaService(data_dir=tmp_path, db_session=MagicMock())

        def fail_save(media):
            assert (dataset_dir / f"{media.id}.png").exists()
            assert (dataset_dir / f"{media.id}-thumb.jpg").exists()
            raise RuntimeError("DB error")

        with (
            patch("app.services.media_service.MediaRepository.save", side_effect=fail_save),
            pytest.raises(RuntimeError, match="DB error"),
        ):
            service.create_image(
                ImageMetadata(project_id=project_id, name="test", image_format=ImageFormat.PNG, data=data)
            )

        assert not list(dataset_dir.iterdir())
        if from_path:
            assert source_path.read_bytes() == original_bytes

    def test_create_image_cleans_up_binary_when_thumbnail_unlink_fails(self, tmp_path):
        project_id = uuid4()
        dataset_dir = tmp_path / "projects" / str(project_id) / "dataset"
        service = MediaService(data_dir=tmp_path, db_session=MagicMock())
        original_unlink = Path.unlink

        def fail_thumbnail_unlink(path, *args, **kwargs):
            if path.name.endswith("-thumb.jpg"):
                raise OSError("thumbnail error")
            return original_unlink(path, *args, **kwargs)

        with (
            patch("app.services.media_service.MediaRepository.save", side_effect=RuntimeError("DB error")),
            patch.object(Path, "unlink", fail_thumbnail_unlink),
            pytest.raises(RuntimeError, match="DB error"),
        ):
            service.create_image(
                ImageMetadata(
                    project_id=project_id,
                    name="test",
                    image_format=ImageFormat.PNG,
                    data=np.zeros((8, 8, 3), dtype=np.uint8),
                )
            )

        assert not list(dataset_dir.glob("*.png"))
        assert len(list(dataset_dir.glob("*-thumb.jpg"))) == 1

    def test_create_video_cleans_up_thumbnail_on_save_failure(self, tmp_path):
        project_id = uuid4()
        dataset_dir = tmp_path / "projects" / str(project_id) / "dataset"
        video_service = MagicMock()
        video_service.get_video_metadata.return_value = MagicMock(width=8, height=8, frame_count=2, fps=30.0)
        video_service.extract_video_frame.return_value = np.zeros((8, 8, 3), dtype=np.uint8)
        service = MediaService(data_dir=tmp_path, video_service=video_service, db_session=MagicMock())

        def fail_save(media):
            assert (dataset_dir / f"{media.id}.mp4").exists()
            assert (dataset_dir / f"{media.id}-thumb.jpg").exists()
            raise RuntimeError("DB error")

        with (
            patch("app.services.media_service.MediaRepository.save", side_effect=fail_save),
            pytest.raises(RuntimeError, match="DB error"),
        ):
            service.create_video(
                project_id=project_id, name="test", video_format=VideoFormat.MP4, data=BytesIO(b"video")
            )

        assert not list(dataset_dir.iterdir())


class TestMediaServicePaths:
    def test_get_media_binary_path_for_image(self, tmp_path):
        service = MediaService(data_dir=tmp_path)
        project_id = uuid4()
        media_id = uuid4()
        image = Image(
            id=media_id,
            type=MediaType.IMAGE,
            project_id=project_id,
            name="sample-image",
            format=ImageFormat.PNG,
            width=100,
            height=50,
            size=123,
            source_id=None,
        )

        path = service.get_media_binary_path(project_id=project_id, media=image)

        assert path == tmp_path / f"projects/{project_id}/dataset/{media_id}.png"

    def test_get_media_binary_path_for_video(self, tmp_path):
        service = MediaService(data_dir=tmp_path)
        project_id = uuid4()
        media_id = uuid4()
        video = Video(
            id=media_id,
            type=MediaType.VIDEO,
            project_id=project_id,
            name="sample-video",
            format=VideoFormat.MP4,
            width=1920,
            height=1080,
            size=321,
            source_id=None,
            fps=30.0,
            frame_count=600,
        )

        path = service.get_media_binary_path(project_id=project_id, media=video)

        assert path == tmp_path / f"projects/{project_id}/dataset/{media_id}.mp4"
