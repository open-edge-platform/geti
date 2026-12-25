# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import func, select

from app.datumaro_converter import SampleMode
from app.db.schema import DatasetItemDB, MediaDB, OmeImageDB, ProjectDB
from app.models import (
    DatasetItemAnnotation,
    DatasetItemAnnotationStatus,
    DatasetItemSubset,
    LabelReference,
    Project,
    Rectangle,
    TaskType,
)
from app.models.media import ImageFormat, MediaType
from app.services.base import InvalidImageError
from app.services.dataset_revision_service import DatasetRevisionService
from app.services.media_numpy_loader import MediaNumpyLoader
from app.services.ome.materialization import OME_PROJECTIONS_FILENAME
from app.services.ome.rendering import OmeRenderingService, parse_channel_override

MAX_SIZE = 10 * 1024 * 1024


@pytest.mark.parametrize("version", ["0.4", "0.5"])
@pytest.mark.parametrize("nested_dir", [None, "specimen.ome.zarr"])
@pytest.mark.parametrize("stream", [False, True])
def test_ingest_ome_zarr_archive_and_delete(
    ome_ingest, db_session, tmp_path: Path, fxt_ome_zarr_zip, version: str, nested_dir: str | None, stream: bool
) -> None:
    service, project_id = ome_ingest
    shards = (1, 1, 1, 32, 32) if version == "0.5" else None
    payload, _ = fxt_ome_zarr_zip(version=version, nested_dir=nested_dir, shards=shards)
    upload = tmp_path / f"sample_{version}.zarr.zip"
    upload.write_bytes(payload)

    media = service.create_ome_image(
        project_id,
        "specimen",
        ImageFormat.OME_ZARR,
        BytesIO(payload) if stream else upload,
        max_size=MAX_SIZE,
        archive=True,
    )

    assert media.type == MediaType.OME_IMAGE
    assert media.format == ImageFormat.OME_ZARR
    assert (media.width, media.height) == (48, 32)
    info_row = db_session.get(OmeImageDB, str(media.id))
    assert info_row is not None
    assert info_row.container_format == "ome_zarr"
    assert not info_row.is_big_tiff
    assert info_row.entrypoint is not None
    assert info_row.files
    storage = service.get_media_storage(project_id, media)
    assert storage.is_directory
    assert storage.effective_path.is_file()
    assert storage.effective_path.name == ("zarr.json" if version == "0.5" else ".zattrs")
    with Image.open(service.get_media_thumbnail_path_by_id(project_id, media.id)) as thumb:
        assert thumb.format == "JPEG"
        assert thumb.size == (256, 256)
    reloaded = service.get_ome_image_info(project_id, media.id)
    assert reloaded.container_format == "ome_zarr"
    assert len(reloaded.pyramid_levels) == 2

    service.delete_media(Mock(spec=Project, id=project_id), media.id)
    db_session.expire_all()
    assert not storage.root.exists()
    assert not service.get_media_thumbnail_path_by_id(project_id, media.id).exists()
    assert db_session.get(MediaDB, str(media.id)) is None
    assert db_session.get(OmeImageDB, str(media.id)) is None


def test_ingest_ome_zarr_rejects_mismatched_and_non_archive(
    ome_ingest, db_session, fxt_ome_assets_dir: Path, fxt_ome_zarr_zip
) -> None:
    service, project_id = ome_ingest
    zarr_zip, _ = fxt_ome_zarr_zip(version="0.5")

    # Non-archive OME-Zarr upload is rejected
    with pytest.raises(InvalidImageError, match="ZIP archive"):
        service.create_ome_image(
            project_id, "specimen", ImageFormat.OME_ZARR, BytesIO(zarr_zip), max_size=MAX_SIZE, archive=False
        )

    # OME-Zarr archive uploaded with OME_TIFF format is rejected
    with pytest.raises(InvalidImageError):
        service.create_ome_image(
            project_id, "specimen", ImageFormat.OME_TIFF, BytesIO(zarr_zip), max_size=MAX_SIZE, archive=True
        )

    # OME-TIFF archive uploaded with OME_ZARR format is rejected
    tiff_zip = BytesIO()
    with ZipFile(tiff_zip, "w") as archive:
        archive.write(fxt_ome_assets_dir / "xyc.ome.tiff", arcname="xyc.ome.tiff")
    with pytest.raises(InvalidImageError):
        service.create_ome_image(
            project_id,
            "specimen",
            ImageFormat.OME_ZARR,
            BytesIO(tiff_zip.getvalue()),
            max_size=MAX_SIZE,
            archive=True,
        )

    assert list((service.projects_dir / str(project_id) / "dataset").iterdir()) == []
    assert db_session.scalar(select(func.count()).select_from(MediaDB)) == 0
    assert db_session.scalar(select(func.count()).select_from(OmeImageDB)) == 0


def test_ingest_ome_zarr_auto_detected_from_plain_zip(ome_ingest, fxt_ome_zarr_zip) -> None:
    service, project_id = ome_ingest
    payload, _ = fxt_ome_zarr_zip(version="0.5")
    media = service.create_ome_image(project_id, "specimen", None, BytesIO(payload), max_size=MAX_SIZE, archive=True)
    assert media.format == ImageFormat.OME_ZARR
    assert service.get_ome_image_info(project_id, media.id).container_format == "ome_zarr"


@pytest.mark.parametrize("version", ["0.4", "0.5"])
def test_ome_zarr_rendering_and_channel_view(ome_ingest, fxt_ome_zarr_zip, version: str) -> None:
    service, project_id = ome_ingest
    payload, _ = fxt_ome_zarr_zip(version=version, shape=(2, 2, 3, 32, 48))
    media = service.create_ome_image(
        project_id, "specimen", ImageFormat.OME_ZARR, BytesIO(payload), max_size=MAX_SIZE, archive=True
    )
    rendering = OmeRenderingService(service)

    default_view = rendering.get_channel_view(project_id, media.id)
    assert default_view.is_default
    assert len(default_view.settings) == 3

    override = parse_channel_override("0|0:1535$FF0000,1|100:1635$00FF00,2|200:1735$0000FF")
    selection = rendering.resolve_render(project_id, media.id, z=0, t=0, level=0, override=override)
    expected_plane = (np.arange(1536).reshape(32, 48) / 1535 * 255).astype(np.uint8)
    expected = np.repeat(expected_plane[..., np.newaxis], 3, axis=2)
    with Image.open(BytesIO(rendering.render(selection))) as rendered:
        np.testing.assert_array_equal(np.asarray(rendered), expected)

    # Pyramid level 1 renders at half resolution
    level1 = rendering.resolve_render(project_id, media.id, z=1, t=1, level=1)
    with Image.open(BytesIO(rendering.render(level1))) as rendered_l1:
        assert rendered_l1.size == (24, 16)

    # Plane thumbnail succeeds
    thumb_bytes = rendering.render_thumbnail(project_id, media.id, z=1, t=1)
    with Image.open(BytesIO(thumb_bytes)) as thumb:
        assert thumb.format == "JPEG"


def test_ome_zarr_annotation_materialization_and_prediction(
    ome_ingest, db_session, tmp_path: Path, fxt_ome_zarr_zip, fxt_db_labels, fxt_project_service, fxt_dataset_service
) -> None:
    service, project_id = ome_ingest
    for label in fxt_db_labels:
        label.project_id = str(project_id)
    db_session.add_all(fxt_db_labels)
    project_db = db_session.get(ProjectDB, str(project_id))
    assert project_db is not None
    project_db.task_type = TaskType.DETECTION
    db_session.flush()
    project = fxt_project_service.get_project_by_id(project_id)

    payload, _ = fxt_ome_zarr_zip(version="0.5", shape=(2, 3, 3, 16, 24), chunks=(1, 1, 1, 8, 8))
    image = service.create_ome_image(
        project_id, "specimen", ImageFormat.OME_ZARR, BytesIO(payload), max_size=MAX_SIZE, archive=True
    )

    # Annotate three planes across training, validation, and testing subsets
    annotations = [
        DatasetItemAnnotation(
            labels=[LabelReference(id=UUID(fxt_db_labels[0].id))],
            shape=Rectangle(x=2, y=3, width=6, height=4),
        )
    ]
    planes = []
    for (z, t), subset in zip(
        [(0, 0), (1, 0), (2, 1)],
        [DatasetItemSubset.TRAINING, DatasetItemSubset.VALIDATION, DatasetItemSubset.TESTING],
        strict=True,
    ):
        plane = fxt_dataset_service.register_ome_plane(project.id, image.id, z=z, t=t)
        fxt_dataset_service.set_dataset_item_annotations(project, plane.id, annotations, True, None)
        fxt_dataset_service.assign_dataset_item_subset(project.id, plane.id, subset)
        planes.append(plane)

    # Materialize dataset revision for training
    workspace = tmp_path / "workspace"
    dataset = fxt_dataset_service.get_dm_dataset(
        project.id,
        project.task,
        DatasetItemAnnotationStatus.WITH_ANNOTATIONS,
        SampleMode.TRAINING,
        ome_plane_dir=workspace,
    )
    assert all((workspace / f"{p.id}.png").is_file() for p in planes)
    revision_service = DatasetRevisionService(service.projects_dir.parent, db_session)
    revision_id = revision_service.save_revision(
        project.id, dataset, ome_projections_path=workspace / OME_PROJECTIONS_FILENAME
    )
    revision_dir = service.projects_dir / str(project.id) / "dataset_revisions" / str(revision_id)
    projections_path = revision_dir / OME_PROJECTIONS_FILENAME
    assert projections_path.is_file()
    manifest = json.loads(projections_path.read_text(encoding="utf-8"))
    records = {entry["media_id"]: entry for entry in manifest["images"]}
    assert str(image.id) in records
    assert records[str(image.id)]["container_format"] == "ome_zarr"
    assert records[str(image.id)]["size_c"] == 3
    assert records[str(image.id)]["channel_projection"]

    # Verify prediction plane binary loading via MediaNumpyLoader / get_plane_binaries
    binaries = service.get_plane_binaries(project.id, image, [(2, 1)])
    assert len(binaries) == 1
    plane_pixels = binaries[2, 1]
    assert plane_pixels.shape == (16, 24, 3)
    assert plane_pixels.dtype == np.uint8

    loader = MediaNumpyLoader(media_service=service)
    loaded = loader.load_media_binary(project.id, planes[-1])
    np.testing.assert_array_equal(loaded, plane_pixels)
    assert os.path.isdir(service.get_media_storage(project.id, image).root)
    assert db_session.scalar(select(func.count()).select_from(DatasetItemDB)) == 3
