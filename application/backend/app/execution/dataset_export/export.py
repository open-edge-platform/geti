# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from uuid import UUID, uuid4

from getidata import Dataset
from getidata.data_formats.base import DataFormat
from getidata.export_import import export_dataset
from getidata.fields import Subset
from getidata.huggingface import upload_dataset_to_huggingface
from loguru import logger
from pathvalidate import sanitize_filename
from sqlalchemy.orm import Session

from app.datumaro_converter import SampleMode
from app.execution.base import Execution, step
from app.models import DatasetFormat, DatasetItemAnnotationStatus, ExportDatasetJobParams, ExportDestination, TaskType
from app.services import DatasetRevisionService, DatasetService, ProjectService


def get_dm_format(dataset_format: DatasetFormat, task_type: TaskType) -> DataFormat:
    """
    Convert DatasetFormat to Datumaro DataFormat.

    YOLO covers several Ultralytics layouts, so its getidata DataFormat is
    selected by the task type of the exported dataset.

    Args:
        dataset_format: DatasetFormat enum value.
        task_type: Task type of the dataset being exported.

    Returns:
        Corresponding DataFormat enum value.
    """
    if dataset_format is DatasetFormat.YOLO:
        yolo_format_mapping = {
            TaskType.CLASSIFICATION: DataFormat.YOLO_ULTRALYTICS_CLS,
            TaskType.DETECTION: DataFormat.YOLO,
            TaskType.INSTANCE_SEGMENTATION: DataFormat.YOLO_ULTRALYTICS_SEG,
        }
        if task_type not in yolo_format_mapping:
            raise ValueError(f"Unsupported task type for YOLO export: {task_type}")
        return yolo_format_mapping[task_type]
    format_mapping = {
        DatasetFormat.COCO: DataFormat.COCO,
        DatasetFormat.VOC: DataFormat.VOC,
    }
    if dataset_format not in format_mapping:
        raise ValueError(f"Unsupported dataset format for export: {dataset_format}")
    return format_mapping[dataset_format]


class ExportDataset(Execution[ExportDatasetJobParams]):
    params_type = ExportDatasetJobParams

    def __init__(
        self,
        staged_datasets_dir: Path,
        dataset_service: DatasetService,
        dataset_revision_service: DatasetRevisionService,
        project_service: ProjectService,
        db_session_factory: Callable[[], AbstractContextManager[Session]],
    ):
        super().__init__()
        self._staged_datasets_dir = staged_datasets_dir
        self._dataset_service = dataset_service
        self._dataset_revision_service = dataset_revision_service
        self._project_service = project_service
        self._db_session_factory = db_session_factory

    @step("Prepare dataset for export", 20)
    def prepare_dataset(self, export_params: ExportDatasetJobParams) -> tuple[UUID, Dataset]:
        with self._db_session_factory() as session:
            if export_params.dataset_id is None:
                self._dataset_service.set_db_session(session)
                annotation_status = (
                    None if export_params.include_unannotated else DatasetItemAnnotationStatus.WITH_ANNOTATIONS
                )
                dataset = self._dataset_service.get_dm_dataset(
                    project_id=export_params.project_id,
                    task=export_params.task,
                    annotation_status=annotation_status,
                    sample_mode=SampleMode.IMPORT_EXPORT,
                    dataset_view_id=export_params.dataset_view_id,
                )
            else:
                self._dataset_revision_service.set_db_session(session)
                dataset = self._dataset_revision_service.load_revision(
                    project_id=export_params.project_id, dataset_revision_id=export_params.dataset_id
                )
            if len(dataset) > 0 and export_params.subsets:
                dataset = dataset.filter_by_subset(subset=[Subset[subset.name] for subset in export_params.subsets])
            if len(dataset) > 0 and export_params.labels:
                dataset = dataset.filter_by_labels(
                    labels=export_params.labels, keep_empty_samples=export_params.include_unannotated
                )
            return uuid4(), dataset

    def _build_zip_archive_name(self, project_id: UUID, export_format: DatasetFormat) -> str:
        with self._db_session_factory() as session:
            self._project_service.set_db_session(session)
            project = self._project_service.get_project_by_id(project_id)
            project_name = project.name
        sanitized_project_name = sanitize_filename(project_name)[:32]
        return "-".join(filter(None, [sanitized_project_name, f"{export_format}-dataset.zip"]))

    @step("Export dataset", 100)
    def export_dataset(
        self,
        dataset_id: UUID,
        dataset: Dataset,
        export_format: DatasetFormat,
        task_type: TaskType,
        project_id: UUID,
    ) -> Path | None:
        target_dir = self._staged_datasets_dir / str(dataset_id)
        logger.info("Exporting dataset {} to {} in {} format", dataset_id, target_dir, export_format)
        target_dir.mkdir(parents=True, exist_ok=True)
        filename = self._build_zip_archive_name(project_id, export_format)
        match export_format:
            case DatasetFormat.COCO | DatasetFormat.YOLO | DatasetFormat.VOC:
                export_dataset(
                    dataset=dataset,
                    data_format=get_dm_format(export_format, task_type),
                    output_path=str(target_dir / filename),
                    as_zip=True,
                )
            case DatasetFormat.GETI:
                export_dataset(
                    dataset=dataset,
                    output_path=str(target_dir / filename),
                    as_zip=True,
                )
            case _:
                raise ValueError(f"Unsupported dataset format for export: {export_format}")
        return target_dir

    @step("Upload dataset to Hugging Face", 100)
    def upload_to_huggingface(self, dataset: Dataset, export_params: ExportDatasetJobParams) -> None:
        """Upload the dataset to a Hugging Face Hub repository instead of writing it to the staging area."""
        if export_params.hf_destination is None:
            # Guarded by ExportDatasetJobParams.validate_hf_destination; kept for type checkers.
            raise ValueError("Hugging Face export requires the hf_destination parameter")
        destination = export_params.hf_destination
        repo_id = f"{destination.repository_owner}/{destination.dataset_name}"
        if export_params.export_format is DatasetFormat.GETI:
            data_format = None
        else:
            data_format = get_dm_format(export_params.export_format, export_params.task.task_type)
        logger.info("Uploading dataset to Hugging Face repository {}", repo_id)
        repo_url = upload_dataset_to_huggingface(
            dataset,
            data_format,
            repo_id,
            token=destination.api_key.get_secret_value(),
            private=destination.private,
            license=destination.license,
        )
        self.pin_message(f"Dataset uploaded to Hugging Face: {repo_url}")

    def execute(self, params: ExportDatasetJobParams) -> None:
        dataset_id, dataset = self.prepare_dataset(params)
        if len(dataset) == 0:
            self.pin_message("Dataset is empty after applying filters. Nothing to export.")
            return
        if params.destination is ExportDestination.HUGGINGFACE:
            self.upload_to_huggingface(dataset, params)
            return
        # The staging dataset id is written to the job metadata only on the zip path:
        # the completed-job UI reads it to offer the download and delete actions for
        # the staged archive. A Hub upload stages nothing, so the id must stay unset
        # there instead of pointing the UI at a staged dataset that does not exist.
        self.update_metadata({"dataset_id": dataset_id})
        self.export_dataset(dataset_id, dataset, params.export_format, params.task.task_type, params.project_id)
