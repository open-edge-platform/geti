# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import tifffile
import zarr
from behave import given, then, when
from behave.runner import Context
from requests import Session

from app.api.schemas import ModelView, ProjectView
from app.api.schemas.jobs import JobView
from app.api.schemas.jobs.training import TrainingMetadata
from app.core.jobs.models import JobType
from app.models.model_revision import ModelFormat, ModelPrecision
from tests.bdd.utils.jobs import expect_job_accepted, wait_for_job_completion


def _build_ome_zarr_zip(pixels: np.ndarray) -> BytesIO:
    """Package a synthetic OME-Zarr v0.5 store with ZCYX axes into an in-memory ZIP archive."""
    with TemporaryDirectory() as tmp_dir:
        stage = Path(tmp_dir)
        store_root = stage / "training.ome.zarr"
        group = zarr.open_group(store=store_root, mode="w", zarr_format=3)
        group.create_array("0", data=pixels, chunks=(1, 1, 32, 32))
        group.attrs["ome"] = {
            "version": "0.5",
            "multiscales": [
                {
                    "version": "0.5",
                    "name": "training",
                    "axes": [
                        {"name": "z", "type": "space"},
                        {"name": "c", "type": "channel"},
                        {"name": "y", "type": "space"},
                        {"name": "x", "type": "space"},
                    ],
                    "datasets": [
                        {
                            "path": "0",
                            "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0, 1.0, 1.0]}],
                        }
                    ],
                }
            ],
        }
        payload = BytesIO()
        with ZipFile(payload, "w", compression=ZIP_DEFLATED) as archive:
            for file_path in sorted(stage.rglob("*")):
                if file_path.is_file():
                    archive.write(file_path, arcname=file_path.relative_to(stage).as_posix())
        payload.seek(0)
        return payload


def _annotate_ome_planes(
    session: Session,
    base_url: str,
    project: ProjectView,
    media_id: str,
    subsets: list[str],
    label_offset: int = 0,
) -> None:
    """Annotate planes z=0..len(subsets)-1 on an uploaded OME image."""
    for z, subset in enumerate(subsets):
        label_id = str(project.task.labels[(z + label_offset) % 2].id)
        response = session.post(
            f"{base_url}/api/projects/{project.id}/dataset/media/{media_id}/annotations",
            params={"z": z, "t": 0},
            json={
                "subset": subset,
                "annotations": [{"labels": [{"id": label_id}], "shape": {"type": "full_image"}}],
            },
        )
        assert response.status_code == 201, response.text


@given("OME-TIFF and OME-Zarr images with annotated planes in every training subset are uploaded")  # pyrefly: ignore
def step_upload_annotated_ome(context: Context) -> None:
    """Upload deterministic OME-TIFF and OME-Zarr fixtures and annotate planes across all subsets."""
    project = cast(ProjectView, context.project)
    session = cast(Session, context.session)
    rng = np.random.default_rng(42)
    tiff_pixels = rng.integers(0, 65536, size=(6, 3, 32, 32), dtype=np.uint16)
    zarr_pixels = rng.integers(0, 65536, size=(6, 3, 32, 32), dtype=np.uint16)

    with BytesIO() as tiff_payload:
        tifffile.imwrite(tiff_payload, tiff_pixels, ome=True, metadata={"axes": "ZCYX"}, photometric="minisblack")
        tiff_payload.seek(0)
        tiff_resp = session.post(
            f"{context.base_url}/api/projects/{project.id}/dataset/media",
            files={"file": ("training.ome.tiff", tiff_payload, "image/tiff")},
        )
    assert tiff_resp.status_code == 201, tiff_resp.text
    tiff_id = tiff_resp.json()["id"]
    assert tiff_resp.json()["type"] == "ome_image", tiff_resp.text

    with _build_ome_zarr_zip(zarr_pixels) as zarr_payload:
        zarr_resp = session.post(
            f"{context.base_url}/api/projects/{project.id}/dataset/media",
            files={"file": ("training.ome.zarr.zip", zarr_payload, "application/zip")},
        )
    assert zarr_resp.status_code == 201, zarr_resp.text
    zarr_id = zarr_resp.json()["id"]
    assert zarr_resp.json()["type"] == "ome_image", zarr_resp.text

    for media_id, expected_format in ((tiff_id, "ome_tiff"), (zarr_id, "ome_zarr")):
        meta_resp = session.get(f"{context.base_url}/api/projects/{project.id}/dataset/media/{media_id}/ome")
        assert meta_resp.status_code == 200, meta_resp.text
        assert meta_resp.json()["container_format"] == expected_format, meta_resp.text

    subsets = ["training"] * 3 + ["validation"] * 2 + ["testing"] * 1
    _annotate_ome_planes(session, str(context.base_url), project, tiff_id, subsets, label_offset=0)
    _annotate_ome_planes(session, str(context.base_url), project, zarr_id, subsets, label_offset=1)


@when("I quantize the model trained on OME planes")  # pyrefly: ignore
def step_quantize_ome_model(context: Context) -> None:
    """Calibrate against the saved OME training revision rather than virtual plane paths."""
    project = cast(ProjectView, context.project)
    session = cast(Session, context.session)
    training_job = cast(JobView, context.job)
    metadata = training_job.metadata
    assert isinstance(metadata, TrainingMetadata)
    response = session.post(
        f"{context.base_url}/api/jobs",
        json={
            "job_type": JobType.QUANTIZE,
            "project_id": str(project.id),
            "parameters": {
                "model_id": str(metadata.model.id),
                "model_architecture_id": metadata.model.architecture,
                "max_calibration_subset_size": 6,
            },
        },
    )
    job = expect_job_accepted(response)
    context.quantization_job = wait_for_job_completion(session, str(context.base_url), job.job_id)


@then("the quantized OME model can be exported as an OpenVINO archive")  # pyrefly: ignore
def step_export_quantized_ome_model(context: Context) -> None:
    """Download a real INT8 model archive and verify its IR artifacts."""
    project = cast(ProjectView, context.project)
    session = cast(Session, context.session)
    metadata = cast(JobView, context.job).metadata
    assert isinstance(metadata, TrainingMetadata)
    response = session.get(f"{context.base_url}/api/projects/{project.id}/models/{metadata.model.id}")
    assert response.status_code == 200, response.text
    model = ModelView.model_validate(response.json())
    variant = next(
        (v for v in model.variants if v.format == ModelFormat.OPENVINO and v.precision == ModelPrecision.INT8), None
    )
    assert variant is not None, "Quantization did not produce an INT8 OpenVINO variant"
    assert variant.weights_size > 0
    response = session.get(
        f"{context.base_url}/api/projects/{project.id}/models/{model.id}/variants/{variant.id}/binary"
    )
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as archive:
        entries = {entry.filename: entry for entry in archive.infolist()}
        for suffix in (".xml", ".bin"):
            assert any(entry.filename.endswith(suffix) and entry.file_size > 0 for entry in entries.values())
        for required_file in ("image.jpg", "demo.py", "utils.py"):
            assert required_file in entries and entries[required_file].file_size > 0
