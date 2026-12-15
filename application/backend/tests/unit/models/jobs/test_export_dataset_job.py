# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models import (
    DatasetFormat,
    ExportDatasetJobParams,
    ExportDestination,
    HFDatasetExportDestination,
    Task,
    TaskType,
)


class TestExportDatasetJobParams:
    @pytest.mark.parametrize(
        ("task_type", "export_format"),
        [
            (TaskType.CLASSIFICATION, DatasetFormat.GETI),
            (TaskType.CLASSIFICATION, DatasetFormat.VOC),
            (TaskType.DETECTION, DatasetFormat.GETI),
            (TaskType.DETECTION, DatasetFormat.COCO),
            (TaskType.DETECTION, DatasetFormat.YOLO),
            (TaskType.INSTANCE_SEGMENTATION, DatasetFormat.GETI),
            (TaskType.INSTANCE_SEGMENTATION, DatasetFormat.COCO),
            (TaskType.INSTANCE_SEGMENTATION, DatasetFormat.YOLO),
        ],
    )
    def test_validate_format_valid(self, task_type: TaskType, export_format: DatasetFormat):
        """Test that valid combinations of task and export format are accepted."""
        try:
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=task_type),
                export_format=export_format,
            )
        except ValidationError:
            pytest.fail("Validation failed for a valid combination.")

    def test_validate_format_yolo_valid_for_multiclass_classification(self):
        """Test that the YOLO format is accepted for single-label classification."""
        params = ExportDatasetJobParams(
            project_id=uuid4(),
            task=Task(task_type=TaskType.CLASSIFICATION, exclusive_labels=True),
            export_format=DatasetFormat.YOLO,
        )
        assert params.export_format is DatasetFormat.YOLO

    def test_validate_format_yolo_invalid_for_multilabel_classification(self):
        """Test that the YOLO format is rejected for multi-label classification."""
        with pytest.raises(ValidationError, match="Export format 'yolo' is only supported for single-label"):
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=TaskType.CLASSIFICATION, exclusive_labels=False),
                export_format=DatasetFormat.YOLO,
            )

    @pytest.mark.parametrize(
        ("task_type", "export_format"),
        [
            (TaskType.CLASSIFICATION, DatasetFormat.COCO),
            (TaskType.DETECTION, DatasetFormat.VOC),
            (TaskType.INSTANCE_SEGMENTATION, DatasetFormat.VOC),
        ],
    )
    def test_validate_format_invalid(self, task_type: TaskType, export_format: DatasetFormat):
        """Test that invalid combinations of task and export format raise a ValueError."""
        with pytest.raises(
            ValidationError, match=f"Export format '{export_format}' is not supported for {task_type} task."
        ):
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=task_type),
                export_format=export_format,
            )

    def test_dataset_id_and_dataset_view_id_mutually_exclusive(self):
        """Test that setting both dataset_id and dataset_view_id raises a ValueError."""
        with pytest.raises(ValidationError, match="dataset_id and dataset_view_id are mutually exclusive"):
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=TaskType.DETECTION),
                export_format=DatasetFormat.COCO,
                dataset_id=uuid4(),
                dataset_view_id=uuid4(),
            )

    def test_dataset_view_id_alone_is_valid(self):
        """Test that dataset_view_id can be set without dataset_id."""
        params = ExportDatasetJobParams(
            project_id=uuid4(),
            task=Task(task_type=TaskType.DETECTION),
            export_format=DatasetFormat.COCO,
            dataset_view_id=uuid4(),
        )
        assert params.dataset_id is None
        assert params.dataset_view_id is not None


class TestExportDestination:
    def _hf_destination(self, **overrides) -> HFDatasetExportDestination:
        fields = {"repository_owner": "acme", "dataset_name": "fruits-coco", "api_key": "hf_secret_token"}
        fields.update(overrides)
        return HFDatasetExportDestination(**fields)

    def test_destination_defaults_to_zip(self):
        """Test that an export request without destination parameters behaves exactly as before."""
        params = ExportDatasetJobParams(
            project_id=uuid4(),
            task=Task(task_type=TaskType.DETECTION),
            export_format=DatasetFormat.COCO,
        )
        assert params.destination is ExportDestination.ZIP
        assert params.hf_destination is None

    def test_huggingface_destination_requires_hf_destination(self):
        """Test that a Hugging Face export without destination details is rejected."""
        with pytest.raises(ValidationError, match="Destination 'huggingface' requires the 'hf_destination' parameter"):
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=TaskType.DETECTION),
                export_format=DatasetFormat.COCO,
                destination=ExportDestination.HUGGINGFACE,
            )

    def test_hf_destination_rejected_for_zip(self):
        """Test that destination details attached to a zip export are rejected."""
        with pytest.raises(ValidationError, match="'hf_destination' is only supported for destination 'huggingface'"):
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=TaskType.DETECTION),
                export_format=DatasetFormat.COCO,
                hf_destination=self._hf_destination(),
            )

    @pytest.mark.parametrize(
        "export_format",
        [DatasetFormat.GETI, DatasetFormat.COCO, DatasetFormat.YOLO],
    )
    def test_every_format_can_be_uploaded_to_hugging_face(self, export_format: DatasetFormat):
        """Test that the Hub destination is offered for every format; the two dimensions validate independently."""
        params = ExportDatasetJobParams(
            project_id=uuid4(),
            task=Task(task_type=TaskType.DETECTION, exclusive_labels=True),
            export_format=export_format,
            destination=ExportDestination.HUGGINGFACE,
            hf_destination=self._hf_destination(),
        )
        assert params.destination is ExportDestination.HUGGINGFACE
        assert params.export_format is export_format

    def test_format_rules_still_apply_for_huggingface_destination(self):
        """Test that the per-task format restrictions are decoupled from (and still enforced for) the destination."""
        with pytest.raises(ValidationError, match="not supported for"):
            ExportDatasetJobParams(
                project_id=uuid4(),
                task=Task(task_type=TaskType.DETECTION),
                export_format=DatasetFormat.VOC,
                destination=ExportDestination.HUGGINGFACE,
                hf_destination=self._hf_destination(),
            )

    def test_hf_destination_validates_each_field(self):
        """Test that repository owner and dataset name are validated per field and the api key is required."""
        with pytest.raises(ValidationError):
            self._hf_destination(repository_owner="")
        with pytest.raises(ValidationError):
            self._hf_destination(dataset_name="")
        with pytest.raises(ValidationError):
            HFDatasetExportDestination(  # pyrefly: ignore[missing-argument]
                repository_owner="acme", dataset_name="fruits-coco"
            )

    @pytest.mark.parametrize("api_key", ["", " ", "   ", " \t\n "])
    def test_hf_destination_rejects_blank_api_key(self, api_key: str):
        """Test that an empty or whitespace-only api key is rejected instead of failing later at Hub authentication."""
        with pytest.raises(ValidationError, match="api_key must be a non-empty Hugging Face access token"):
            self._hf_destination(api_key=api_key)

    def test_hf_destination_accepts_api_key_with_surrounding_whitespace(self):
        """Test that a real token still passes when it carries incidental surrounding whitespace."""
        destination = self._hf_destination(api_key=" hf_secret_token ")
        assert destination.api_key.get_secret_value() == " hf_secret_token "

    def test_hf_destination_defaults(self):
        """Test the reviewed defaults: private repository, no license."""
        destination = self._hf_destination()
        assert destination.private is True
        assert destination.license is None

    def test_api_key_is_masked_in_ordinary_serialization(self):
        """Test that the api key never appears in plaintext in ordinary JSON serialization."""
        params = ExportDatasetJobParams(
            project_id=uuid4(),
            task=Task(task_type=TaskType.DETECTION),
            export_format=DatasetFormat.COCO,
            destination=ExportDestination.HUGGINGFACE,
            hf_destination=self._hf_destination(private=False, license="Apache 2.0"),
        )
        serialized = params.model_dump_json()
        assert "hf_secret_token" not in serialized
        assert '"api_key":"**********"' in serialized

    def test_api_key_is_revealed_only_in_ipc_serialization(self):
        """Test that the worker IPC payload reveals the api key and round-trips into the params model."""
        params = ExportDatasetJobParams(
            project_id=uuid4(),
            task=Task(task_type=TaskType.DETECTION),
            export_format=DatasetFormat.COCO,
            destination=ExportDestination.HUGGINGFACE,
            hf_destination=self._hf_destination(),
        )
        ipc_json = params.to_ipc_json()
        assert "hf_secret_token" in ipc_json
        restored = ExportDatasetJobParams.model_validate_json(ipc_json)
        assert restored.hf_destination is not None
        assert restored.hf_destination.api_key.get_secret_value() == "hf_secret_token"
