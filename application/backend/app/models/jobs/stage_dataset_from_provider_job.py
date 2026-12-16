# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
from typing import ClassVar
from uuid import UUID

from pydantic import SecretStr, SerializationInfo, field_serializer

from app.core.jobs.models import Job, JobParams, JobStatus, JobType
from app.models.dataset_provider import RoboflowUniverseSource
from app.utils.provider_staging import clean_provider_staging, publish_provider_archive


class StageDatasetFromProviderParams(JobParams):
    confidential: ClassVar[bool] = True

    staged_dataset_id: UUID
    source: RoboflowUniverseSource
    api_key: SecretStr | None
    bytes_received: int | None = None
    bytes_total: int | None = None

    @field_serializer("api_key", when_used="json")
    def serialize_api_key(self, value: SecretStr | None, info: SerializationInfo) -> str | None:
        if value is None:
            return None
        return value.get_secret_value() if (info.context or {}).get("reveal_secrets") else str(value)

    def clear_secrets(self) -> None:
        self.api_key = None


class StageDatasetFromProviderJob(Job[StageDatasetFromProviderParams]):
    job_type: JobType = JobType.STAGE_DATASET_FROM_PROVIDER
    staged_datasets_dir: Path

    def finish(self) -> None:
        if self.status == JobStatus.CANCELLING:
            self.cancel()
            return
        # Decide cancellation and commit in the control plane so clients can only open a committed ZIP.
        try:
            publish_provider_archive(self.staged_datasets_dir, self.params.staged_dataset_id)
        except OSError:
            self.fail("Could not publish the Roboflow dataset in staging")
        else:
            self.message = "Roboflow dataset is ready for preparation"
            super().finish()

    def on_complete(self) -> None:
        clean_provider_staging(self.staged_datasets_dir, self.params.staged_dataset_id)
