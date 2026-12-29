# Copyright (C) 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections.abc import Generator
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import pytest
import zarr
from sqlalchemy.orm import Session

from app.services import (
    DatasetRevisionService,
    DatasetService,
    LabelService,
    MediaService,
    ModelService,
    PipelineService,
    ProjectService,
    SystemService,
)
from app.services.dataset_view_service import DatasetViewService
from app.services.event.event_bus import EventBus
from app.services.video import VideoService


class OmeZarrZipBuilder(Protocol):
    """Callable factory that builds an in-memory zipped OME-Zarr archive and its level-0 pixel array."""

    def __call__(
        self,
        *,
        version: str = "0.5",
        nested_dir: str | None = "specimen.ome.zarr",
        axes: str = "TZCYX",
        shape: tuple[int, ...] = (2, 3, 3, 32, 48),
        chunks: tuple[int, ...] = (1, 1, 1, 16, 16),
        shards: tuple[int, ...] | None = None,
        levels: int = 2,
    ) -> tuple[bytes, np.ndarray]: ...


@pytest.fixture(scope="session")
def fxt_ome_assets_dir() -> Path:
    """Return the directory containing static OME-TIFF test assets."""
    return Path(__file__).parents[2] / "assets" / "ome"


@pytest.fixture
def fxt_ome_zarr_zip(tmp_path: Path) -> OmeZarrZipBuilder:
    """Return a factory that builds zipped OME-Zarr v0.4/v0.5 archives backed by ``tmp_path``."""
    counter = 0

    def _build(
        *,
        version: str = "0.5",
        nested_dir: str | None = "specimen.ome.zarr",
        axes: str = "TZCYX",
        shape: tuple[int, ...] = (2, 3, 3, 32, 48),
        chunks: tuple[int, ...] = (1, 1, 1, 16, 16),
        shards: tuple[int, ...] | None = None,
        levels: int = 2,
    ) -> tuple[bytes, np.ndarray]:
        nonlocal counter
        counter += 1
        stage = tmp_path / f"stage_{counter}_{version}_{nested_dir or 'flat'}"
        store_root = stage / nested_dir if nested_dir else stage
        store_root.mkdir(parents=True, exist_ok=True)
        zarr_format = 3 if version == "0.5" else 2
        group = zarr.open_group(store=store_root, mode="w", zarr_format=zarr_format)

        axis_sizes = dict(zip(axes, shape, strict=True))
        size_x = axis_sizes["X"]
        grid = np.indices(shape, dtype=np.int64)
        values = np.zeros(shape, dtype=np.int64)
        multipliers = {"T": 10000, "Z": 1000, "C": 100, "Y": size_x, "X": 1}
        for idx, axis in enumerate(axes):
            values += grid[idx] * multipliers[axis]
        full_data = values.astype(np.uint16)

        axis_types = {"T": "time", "C": "channel", "Z": "space", "Y": "space", "X": "space"}
        axes_meta = [{"name": axis.lower(), "type": axis_types[axis]} for axis in axes]
        datasets: list[dict[str, Any]] = []
        for level in range(levels):
            factor = 2**level
            slices = tuple(slice(None, None, factor) if axis in ("X", "Y") else slice(None) for axis in axes)
            level_data = np.ascontiguousarray(full_data[slices])
            level_chunks = tuple(min(c, s) for c, s in zip(chunks, level_data.shape, strict=True))
            kwargs: dict[str, Any] = {"chunks": level_chunks}
            if zarr_format == 3 and shards is not None:
                level_shards = tuple(
                    max(c, min(sh, s) - (min(sh, s) % c)) if min(sh, s) >= c else c
                    for sh, c, s in zip(shards, level_chunks, level_data.shape, strict=True)
                )
                kwargs["shards"] = level_shards
            group.create_array(str(level), data=level_data, **kwargs)
            scales = [float(factor) if axis in ("X", "Y") else 1.0 for axis in axes]
            datasets.append({"path": str(level), "coordinateTransformations": [{"type": "scale", "scale": scales}]})

        omero = {
            "channels": [
                {"label": f"Ch{i}", "color": color, "window": {"min": 0, "max": 65535, "start": 0, "end": 65535}}
                for i, color in enumerate(("FF0000", "00FF00", "0000FF"))
            ]
        }
        multiscale = {"version": version, "name": "specimen", "axes": axes_meta, "datasets": datasets}
        if version == "0.5":
            group.attrs["ome"] = {"version": "0.5", "multiscales": [multiscale], "omero": omero}
        else:
            group.attrs["multiscales"] = [multiscale]
            group.attrs["omero"] = omero

        buffer = BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            for file_path in sorted(stage.rglob("*")):
                if file_path.is_file():
                    archive.write(file_path, arcname=file_path.relative_to(stage).as_posix())
        return buffer.getvalue(), full_data

    return _build


@pytest.fixture
def ome_ingest(db_session, fxt_db_projects, tmp_path):
    project = fxt_db_projects[0]
    db_session.add(project)
    db_session.flush()
    return MediaService(tmp_path, db_session=db_session), UUID(project.id)


@pytest.fixture
def fxt_projects_dir(tmp_path: Path) -> Generator[Path]:
    """Set up a temporary data directory for tests."""
    projects_dir = Path(tmp_path / "projects")
    projects_dir.mkdir(parents=True, exist_ok=True)
    yield projects_dir


@pytest.fixture
def fxt_system_service() -> SystemService:
    """Fixture to create a SystemService instance."""
    return SystemService()


@pytest.fixture
def fxt_pipeline_service(
    fxt_event_bus: EventBus,
    db_session: Session,
    fxt_system_service: SystemService,
    fxt_projects_dir: Path,
) -> PipelineService:
    """Fixture to create a PipelineService instance."""
    return PipelineService(
        event_bus=fxt_event_bus,
        db_session=db_session,
        system_service=fxt_system_service,
        model_service=ModelService(data_dir=fxt_projects_dir.parent, db_session=db_session),
    )


@pytest.fixture
def fxt_label_service(db_session: Session, fxt_event_bus: EventBus) -> LabelService:
    """Fixture to create a LabelService instance."""
    return LabelService(db_session=db_session, event_bus=fxt_event_bus)


@pytest.fixture
def fxt_project_service(
    fxt_projects_dir: Path, db_session: Session, fxt_pipeline_service: PipelineService, fxt_label_service: LabelService
) -> ProjectService:
    """Fixture to create a ProjectService instance."""
    return ProjectService(
        fxt_projects_dir.parent,
        db_session=db_session,
        pipeline_service=fxt_pipeline_service,
        label_service=fxt_label_service,
    )


@pytest.fixture
def fxt_media_service(
    fxt_projects_dir: Path,
    db_session: Session,
) -> MediaService:
    """Fixture to create a MediaService instance."""
    return MediaService(
        data_dir=fxt_projects_dir.parent,
        db_session=db_session,
        video_service=VideoService(),
    )


@pytest.fixture
def fxt_dataset_service(
    fxt_label_service: LabelService,
    fxt_media_service: MediaService,
    db_session: Session,
) -> DatasetService:
    """Fixture to create a DatasetService instance."""
    return DatasetService(label_service=fxt_label_service, media_service=fxt_media_service, db_session=db_session)


@pytest.fixture
def fxt_dataset_revision_service(
    fxt_projects_dir: Path,
    db_session: Session,
) -> DatasetRevisionService:
    """Fixture to create a DatasetRevisionService instance."""
    return DatasetRevisionService(data_dir=fxt_projects_dir.parent, db_session=db_session)


@pytest.fixture
def fxt_dataset_view_service(
    db_session: Session,
) -> DatasetViewService:
    """Fixture to create a DatasetViewService instance."""
    return DatasetViewService(db_session=db_session)
