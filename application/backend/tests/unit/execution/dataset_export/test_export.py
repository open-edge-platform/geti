# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest
from getidata import Dataset
from getidata.data_formats.base import DataFormat
from getidata.fields import Subset

from app.datumaro_converter import SampleMode
from app.execution import ExportDataset
from app.models import (
    DatasetFormat,
    DatasetItemAnnotationStatus,
    DatasetItemSubset,
    ExportDatasetJobParams,
    ExportDestination,
    HFDatasetExportDestination,
    Task,
    TaskType,
)


@pytest.fixture
def fxt_project_service() -> Mock:
    return Mock()


@pytest.fixture
def fxt_export(
    fxt_staged_datasets_dir: Path,
    fxt_dataset_service: Mock,
    fxt_dataset_revision_service: Mock,
    fxt_project_service: Mock,
    fxt_db_session_factory: Callable,
) -> ExportDataset:
    fxt_project_service.get_project_by_id.return_value.name = "my_project"
    return ExportDataset(
        staged_datasets_dir=fxt_staged_datasets_dir,
        dataset_service=fxt_dataset_service,
        dataset_revision_service=fxt_dataset_revision_service,
        project_service=fxt_project_service,
        db_session_factory=fxt_db_session_factory,
    )


@pytest.fixture
def fxt_export_params() -> ExportDatasetJobParams:
    return ExportDatasetJobParams(
        project_id=uuid4(),
        task=Task(task_type=TaskType.DETECTION),
        export_format=DatasetFormat.COCO,
        labels=["label1", "label2"],
        subsets=[DatasetItemSubset.TRAINING, DatasetItemSubset.VALIDATION],
        include_unannotated=False,
    )


class TestDatasetExporter:
    @pytest.mark.parametrize(
        "include_unannotated, subsets, labels",
        [
            (True, [DatasetItemSubset.TESTING], ["label1"]),
            (False, [DatasetItemSubset.TRAINING, DatasetItemSubset.VALIDATION], ["label1", "label2"]),
            (True, None, None),
        ],
    )
    def test_prepare_project_dataset(
        self,
        include_unannotated: bool,
        subsets: list[DatasetItemSubset] | None,
        labels: list[str] | None,
        fxt_export: ExportDataset,
        fxt_dataset_service: Mock,
        fxt_export_params: ExportDatasetJobParams,
    ):
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 10
        dataset.filter_by_subset.return_value = dataset
        dataset.filter_by_labels.return_value = dataset
        fxt_dataset_service.get_dm_dataset.return_value = dataset
        fxt_export_params.include_unannotated = include_unannotated
        fxt_export_params.subsets = subsets
        fxt_export_params.labels = labels

        fxt_export.prepare_dataset(fxt_export_params)

        fxt_dataset_service.get_dm_dataset.assert_called_once_with(
            project_id=fxt_export_params.project_id,
            task=fxt_export_params.task,
            annotation_status=None if include_unannotated else DatasetItemAnnotationStatus.WITH_ANNOTATIONS,
            sample_mode=SampleMode.IMPORT_EXPORT,
            dataset_view_id=None,
        )
        if subsets:
            dataset.filter_by_subset.assert_called_once_with(subset=[Subset[subset.name] for subset in subsets])
        if labels:
            dataset.filter_by_labels.assert_called_once_with(
                labels=labels, keep_empty_samples=fxt_export_params.include_unannotated
            )

    def test_prepare_project_dataset_with_dataset_view(
        self,
        fxt_export: ExportDataset,
        fxt_dataset_service: Mock,
        fxt_export_params: ExportDatasetJobParams,
    ):
        """The dataset view id is forwarded to the dataset service when the export is view-scoped."""
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 10
        fxt_dataset_service.get_dm_dataset.return_value = dataset
        dataset_view_id = uuid4()
        fxt_export_params.dataset_view_id = dataset_view_id

        fxt_export.prepare_dataset(fxt_export_params)

        fxt_dataset_service.get_dm_dataset.assert_called_once_with(
            project_id=fxt_export_params.project_id,
            task=fxt_export_params.task,
            annotation_status=DatasetItemAnnotationStatus.WITH_ANNOTATIONS,
            sample_mode=SampleMode.IMPORT_EXPORT,
            dataset_view_id=dataset_view_id,
        )

    @pytest.mark.parametrize(
        "subsets, labels",
        [
            ([DatasetItemSubset.TESTING], ["label1"]),
            ([DatasetItemSubset.TRAINING, DatasetItemSubset.VALIDATION], ["label1", "label2"]),
            (None, None),
        ],
    )
    def test_prepare_dataset_revision(
        self,
        subsets: list[DatasetItemSubset] | None,
        labels: list[str] | None,
        fxt_export: ExportDataset,
        fxt_dataset_revision_service: Mock,
        fxt_export_params: ExportDatasetJobParams,
    ):
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 10
        dataset.filter_by_subset.return_value = dataset
        dataset.filter_by_labels.return_value = dataset
        fxt_dataset_revision_service.load_revision.return_value = dataset
        fxt_export_params.dataset_id = uuid4()
        fxt_export_params.subsets = subsets
        fxt_export_params.labels = labels

        dataset_id, _ = fxt_export.prepare_dataset(fxt_export_params)

        assert dataset_id != fxt_export_params.dataset_id
        fxt_dataset_revision_service.load_revision.assert_called_once_with(
            project_id=fxt_export_params.project_id,
            dataset_revision_id=fxt_export_params.dataset_id,
        )
        if subsets:
            dataset.filter_by_subset.assert_called_once_with(subset=[Subset[subset.name] for subset in subsets])
        if labels:
            dataset.filter_by_labels.assert_called_once_with(
                labels=labels, keep_empty_samples=fxt_export_params.include_unannotated
            )

    @pytest.mark.parametrize(
        "export_format, task_type, data_format",
        [
            (DatasetFormat.COCO, TaskType.DETECTION, DataFormat.COCO),
            (DatasetFormat.YOLO, TaskType.DETECTION, DataFormat.YOLO),
            (DatasetFormat.YOLO, TaskType.CLASSIFICATION, DataFormat.YOLO_ULTRALYTICS_CLS),
            (DatasetFormat.YOLO, TaskType.INSTANCE_SEGMENTATION, DataFormat.YOLO_ULTRALYTICS_SEG),
            (DatasetFormat.VOC, TaskType.CLASSIFICATION, DataFormat.VOC),
        ],
    )
    def test_export_dataset(
        self,
        export_format: DatasetFormat,
        task_type: TaskType,
        data_format: DataFormat,
        fxt_export: ExportDataset,
        fxt_staged_datasets_dir: Path,
    ):
        dataset = MagicMock(spec=Dataset)
        dataset_id = uuid4()
        project_id = uuid4()

        with patch("app.execution.dataset_export.export.export_dataset") as mock_export_dataset:
            target_dir = fxt_export.export_dataset(dataset_id, dataset, export_format, task_type, project_id)

            assert target_dir
            assert target_dir == fxt_staged_datasets_dir / str(dataset_id)
            mock_export_dataset.assert_called_once_with(
                dataset=dataset,
                data_format=data_format,
                output_path=str(fxt_staged_datasets_dir / str(dataset_id) / f"my_project-{export_format}-dataset.zip"),
                as_zip=True,
            )

    def test_export_dataset_geti(self, fxt_export: ExportDataset, fxt_staged_datasets_dir: Path):
        dataset = MagicMock(spec=Dataset)
        dataset_id = uuid4()
        project_id = uuid4()

        with (
            patch("app.execution.dataset_export.export.export_dataset") as mock_export_dataset,
        ):
            target_dir = fxt_export.export_dataset(
                dataset_id, dataset, DatasetFormat.GETI, TaskType.DETECTION, project_id
            )

            assert target_dir
            assert target_dir == fxt_staged_datasets_dir / str(dataset_id)
            mock_export_dataset.assert_called_once_with(
                dataset=dataset,
                output_path=str(target_dir / f"my_project-{DatasetFormat.GETI}-dataset.zip"),
                as_zip=True,
            )

    def test_execute(self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams):
        dataset_id = uuid4()
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 10

        with (
            patch.object(fxt_export, "prepare_dataset", return_value=(dataset_id, dataset)) as mock_prepare,
            patch.object(fxt_export, "export_dataset") as mock_export,
            patch.object(fxt_export, "update_metadata") as mock_update_metadata,
        ):
            fxt_export.execute(fxt_export_params)

            mock_prepare.assert_called_once_with(fxt_export_params)
            mock_update_metadata.assert_called_once_with({"dataset_id": dataset_id})
            mock_export.assert_called_once_with(
                dataset_id,
                dataset,
                fxt_export_params.export_format,
                fxt_export_params.task.task_type,
                fxt_export_params.project_id,
            )

    def test_execute_empty_dataset(self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams):
        dataset_id = uuid4()
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 0

        with (
            patch.object(fxt_export, "prepare_dataset", return_value=(dataset_id, dataset)) as mock_prepare,
            patch.object(fxt_export, "export_dataset") as mock_export,
            patch.object(fxt_export, "pin_message") as mock_pin_message,
        ):
            fxt_export.execute(fxt_export_params)

            mock_prepare.assert_called_once_with(fxt_export_params)
            mock_pin_message.assert_called_once_with("Dataset is empty after applying filters. Nothing to export.")
            mock_export.assert_not_called()

    def test_upload_to_huggingface(self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams):
        dataset = MagicMock(spec=Dataset)
        fxt_export_params.destination = ExportDestination.HUGGINGFACE
        fxt_export_params.hf_destination = HFDatasetExportDestination(
            repository_owner="acme",
            dataset_name="fruits-coco",
            private=False,
            license="Apache 2.0",
            api_key="hf_secret_token",
        )

        with (
            patch("app.execution.dataset_export.export.upload_dataset_to_huggingface") as mock_upload,
            patch.object(fxt_export, "pin_message") as mock_pin_message,
        ):
            mock_upload.return_value = "https://huggingface.co/datasets/acme/fruits-coco"
            fxt_export.upload_to_huggingface(dataset, fxt_export_params)

            mock_upload.assert_called_once_with(
                dataset,
                DataFormat.COCO,
                "acme/fruits-coco",
                token="hf_secret_token",
                private=False,
                license="Apache 2.0",
            )
            mock_pin_message.assert_called_once_with(
                "Dataset uploaded to Hugging Face: https://huggingface.co/datasets/acme/fruits-coco"
            )

    def test_upload_to_huggingface_geti_format_uses_native_layout(
        self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams
    ):
        """The Geti format maps to the native getidata layout of the upload sink."""
        dataset = MagicMock(spec=Dataset)
        fxt_export_params.export_format = DatasetFormat.GETI
        fxt_export_params.destination = ExportDestination.HUGGINGFACE
        fxt_export_params.hf_destination = HFDatasetExportDestination(
            repository_owner="acme", dataset_name="fruits-geti", api_key="hf_secret_token"
        )

        with patch("app.execution.dataset_export.export.upload_dataset_to_huggingface") as mock_upload:
            mock_upload.return_value = "https://huggingface.co/datasets/acme/fruits-geti"
            fxt_export.upload_to_huggingface(dataset, fxt_export_params)

            assert mock_upload.call_args.args[1] is None

    def test_upload_to_huggingface_without_destination_raises(
        self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams
    ):
        """The upload step refuses to run without a destination (defensive; params validation normally prevents it)."""
        dataset = MagicMock(spec=Dataset)
        fxt_export_params.destination = ExportDestination.HUGGINGFACE
        fxt_export_params.hf_destination = None

        with (
            patch("app.execution.dataset_export.export.upload_dataset_to_huggingface") as mock_upload,
            pytest.raises(ValueError, match="hf_destination"),
        ):
            fxt_export.upload_to_huggingface(dataset, fxt_export_params)

        mock_upload.assert_not_called()

    def test_execute_huggingface_destination_uploads_instead_of_exporting(
        self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams
    ):
        """A Hub-destination job uploads instead of exporting and leaves the staging dataset id unset."""
        dataset_id = uuid4()
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 10
        fxt_export_params.destination = ExportDestination.HUGGINGFACE
        fxt_export_params.hf_destination = HFDatasetExportDestination(
            repository_owner="acme", dataset_name="fruits-coco", api_key="hf_secret_token"
        )

        with (
            patch.object(fxt_export, "prepare_dataset", return_value=(dataset_id, dataset)) as mock_prepare,
            patch.object(fxt_export, "upload_to_huggingface") as mock_upload,
            patch.object(fxt_export, "export_dataset") as mock_export,
            patch.object(fxt_export, "update_metadata") as mock_update_metadata,
        ):
            fxt_export.execute(fxt_export_params)

            mock_prepare.assert_called_once_with(fxt_export_params)
            # A Hub upload stages nothing, so the job metadata must not carry a
            # staging dataset id: the completed-job UI would otherwise offer a
            # download link to a staged dataset that does not exist.
            mock_update_metadata.assert_not_called()
            mock_upload.assert_called_once_with(dataset, fxt_export_params)
            mock_export.assert_not_called()

    def test_execute_zip_destination_is_unchanged(
        self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams
    ):
        dataset_id = uuid4()
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 10

        with (
            patch.object(fxt_export, "prepare_dataset", return_value=(dataset_id, dataset)) as mock_prepare,
            patch.object(fxt_export, "upload_to_huggingface") as mock_upload,
            patch.object(fxt_export, "export_dataset") as mock_export,
            patch.object(fxt_export, "update_metadata") as mock_update_metadata,
        ):
            fxt_export.execute(fxt_export_params)

            mock_prepare.assert_called_once_with(fxt_export_params)
            mock_update_metadata.assert_called_once_with({"dataset_id": dataset_id})
            mock_export.assert_called_once_with(
                dataset_id,
                dataset,
                fxt_export_params.export_format,
                fxt_export_params.task.task_type,
                fxt_export_params.project_id,
            )
            mock_upload.assert_not_called()

    def test_execute_empty_dataset_skips_upload_for_huggingface_destination(
        self, fxt_export: ExportDataset, fxt_export_params: ExportDatasetJobParams
    ):
        """An empty-after-filters dataset short-circuits exactly as it does today, without contacting the Hub."""
        dataset_id = uuid4()
        dataset = MagicMock(spec=Dataset)
        dataset.__len__.return_value = 0
        fxt_export_params.destination = ExportDestination.HUGGINGFACE
        fxt_export_params.hf_destination = HFDatasetExportDestination(
            repository_owner="acme", dataset_name="fruits-coco", api_key="hf_secret_token"
        )

        with (
            patch.object(fxt_export, "prepare_dataset", return_value=(dataset_id, dataset)),
            patch.object(fxt_export, "upload_to_huggingface") as mock_upload,
            patch.object(fxt_export, "export_dataset") as mock_export,
            patch.object(fxt_export, "pin_message") as mock_pin_message,
        ):
            fxt_export.execute(fxt_export_params)

            mock_pin_message.assert_called_once_with("Dataset is empty after applying filters. Nothing to export.")
            mock_upload.assert_not_called()
            mock_export.assert_not_called()
