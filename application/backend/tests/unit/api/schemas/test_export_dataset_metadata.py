# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from uuid import uuid4

from app.api.schemas.jobs.dataset_export import ExportDatasetMetadata
from app.models import (
    DatasetFormat,
    ExportDatasetJob,
    ExportDatasetJobParams,
    ExportDestination,
    HFDatasetExportDestination,
    Task,
    TaskType,
)


def _make_export_job(destination: ExportDestination, dataset_id=None) -> ExportDatasetJob:
    """Build an export job the way the jobs router does, with an optional dataset revision."""
    hf_destination = (
        HFDatasetExportDestination(repository_owner="acme", dataset_name="fruits-coco", api_key="hf_secret_token")
        if destination is ExportDestination.HUGGINGFACE
        else None
    )
    params = ExportDatasetJobParams(
        project_id=uuid4(),
        task=Task(task_type=TaskType.DETECTION),
        export_format=DatasetFormat.COCO,
        destination=destination,
        dataset_id=dataset_id,
        hf_destination=hf_destination,
    )
    return ExportDatasetJob(project_id=params.project_id, params=params)


class TestExportDatasetMetadata:
    def test_zip_export_exposes_the_dataset_id(self):
        """The metadata of a zip export carries the dataset id the completed-job UI downloads."""
        dataset_id = uuid4()
        metadata = ExportDatasetMetadata.model_validate(_make_export_job(ExportDestination.ZIP, dataset_id))
        assert metadata.dataset_id == dataset_id

    def test_hugging_face_export_does_not_expose_a_dataset_id(self):
        """A Hub upload stages nothing, so its metadata never carries a dataset id."""
        metadata = ExportDatasetMetadata.model_validate(_make_export_job(ExportDestination.HUGGINGFACE))
        assert metadata.dataset_id is None

    def test_hugging_face_export_of_a_revision_does_not_expose_the_revision_id(self):
        """Even a revision-scoped Hub export must not leak the revision id as a staged dataset id."""
        revision_id = uuid4()
        metadata = ExportDatasetMetadata.model_validate(_make_export_job(ExportDestination.HUGGINGFACE, revision_id))
        assert metadata.dataset_id is None
