# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, SerializationInfo, field_serializer, field_validator, model_validator

from app.core.jobs.models import JobParams, JobType, ProjectJob
from app.models import DatasetFormat, DatasetItemSubset
from app.models.project import Task
from app.models.task import TaskType

VALID_FORMATS_PER_TASK = {
    TaskType.CLASSIFICATION: [DatasetFormat.GETI, DatasetFormat.VOC, DatasetFormat.YOLO],
    TaskType.DETECTION: [DatasetFormat.GETI, DatasetFormat.COCO, DatasetFormat.YOLO],
    TaskType.INSTANCE_SEGMENTATION: [DatasetFormat.GETI, DatasetFormat.COCO, DatasetFormat.YOLO],
}


class ExportDestination(StrEnum):
    ZIP = "zip"  # today's behavior: archive in the staging area
    HUGGINGFACE = "huggingface"  # upload the format tree to a Hub dataset repository


class HFDatasetExportDestination(BaseModel):
    """Destination parameters of a Hugging Face Hub dataset upload.

    The Hub access token rides as a 'SecretStr' and stays masked in every
    ordinary serialization; the plain value is revealed only in the worker
    IPC payload (see 'JobParams.to_ipc_json'), following the credentials
    pattern of the Roboflow Universe import design. The repository ID is
    composed at submission as 'repository_owner/dataset_name'; there is no
    bare-name resolution against the token owner's namespace.
    """

    repository_owner: str = Field(min_length=1, description="Hub namespace: a personal account or organization")
    dataset_name: str = Field(min_length=1, description="Dataset repository name")
    private: bool = Field(True, description="Whether the created repository is private")
    license: str | None = Field(None, description="Optional free-text license recorded on the dataset card")
    api_key: SecretStr = Field(..., description="Hub access token supplied with the request")

    @field_validator("api_key")
    @classmethod
    def validate_api_key_not_blank(cls, value: SecretStr) -> SecretStr:
        """Reject blank tokens at the request boundary instead of failing later at Hub authentication."""
        if not value.get_secret_value().strip():
            raise ValueError("api_key must be a non-empty Hugging Face access token")
        return value

    @field_serializer("api_key", when_used="json")
    def serialize_api_key(self, value: SecretStr | None, info: SerializationInfo) -> str | None:
        if value is None:
            return None
        if (info.context or {}).get("reveal_secrets"):
            return value.get_secret_value()
        return "**********"


class ExportDatasetJobParams(JobParams):
    dataset_id: UUID | None = None
    dataset_view_id: UUID | None = None
    project_id: UUID
    task: Task
    export_format: DatasetFormat
    destination: ExportDestination = ExportDestination.ZIP
    hf_destination: HFDatasetExportDestination | None = None
    labels: list[str] | None = None
    subsets: list[DatasetItemSubset] | None = None
    include_unannotated: bool = True

    @model_validator(mode="after")
    def validate_format(self) -> "ExportDatasetJobParams":
        """Validate that the export format is compatible with the task type."""
        if (
            self.task.task_type in VALID_FORMATS_PER_TASK
            and self.export_format not in VALID_FORMATS_PER_TASK[self.task.task_type]
        ):
            allowed = ", ".join(f.value for f in VALID_FORMATS_PER_TASK[self.task.task_type])
            raise ValueError(
                f"Export format '{self.export_format}' is not supported for {self.task.task_type} task. "
                f"Allowed formats are: {allowed}"
            )
        if (
            self.export_format is DatasetFormat.YOLO
            and self.task.task_type is TaskType.CLASSIFICATION
            and not self.task.is_multiclass
        ):
            raise ValueError(
                "Export format 'yolo' is only supported for single-label classification projects. "
                "Multi-label classification datasets cannot be represented in the YOLO classification "
                "format, which stores each image in the folder of a single class."
            )
        return self

    @model_validator(mode="after")
    def validate_dataset_id_and_view_mutually_exclusive(self) -> "ExportDatasetJobParams":
        """Validate that dataset_id and dataset_view_id are not both set."""
        if self.dataset_id is not None and self.dataset_view_id is not None:
            raise ValueError("dataset_id and dataset_view_id are mutually exclusive")
        return self

    @model_validator(mode="after")
    def validate_hf_destination(self) -> "ExportDatasetJobParams":
        """Validate that the Hugging Face destination parameters are set iff the destination is Hugging Face."""
        if self.destination is ExportDestination.HUGGINGFACE and self.hf_destination is None:
            raise ValueError("Destination 'huggingface' requires the 'hf_destination' parameter")
        if self.destination is ExportDestination.ZIP and self.hf_destination is not None:
            raise ValueError("'hf_destination' is only supported for destination 'huggingface'")
        return self


class ExportDatasetJob(ProjectJob[ExportDatasetJobParams]):
    job_type: JobType = JobType.EXPORT_DATASET  # pyrefly: ignore[bad-override]
    params: ExportDatasetJobParams
