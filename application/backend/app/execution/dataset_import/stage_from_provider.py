# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

from app.core.run import ExecutionContext
from app.execution.base import Execution, ExecutionErr
from app.models.jobs.stage_dataset_from_provider_job import StageDatasetFromProviderParams
from app.settings import ProviderStagingSettings
from app.utils.provider_staging import STAGED_ARCHIVE_FILENAME, provider_work_dir

from .provider_archive import validate_provider_archive
from .provider_download import TransferBudget
from .roboflow_provider import RoboflowUniverseProvider


class StageDatasetFromProvider(Execution[StageDatasetFromProviderParams]):
    params_type = StageDatasetFromProviderParams

    def __init__(self, staged_datasets_dir: Path, limits: ProviderStagingSettings) -> None:
        super().__init__()
        self._staged_datasets_dir = staged_datasets_dir
        self._limits = limits

    def parse_params(self, ctx: ExecutionContext) -> StageDatasetFromProviderParams:
        try:
            return super().parse_params(ctx)
        finally:
            ctx.payload = ""

    def execute(self, params: StageDatasetFromProviderParams) -> None:
        archive_dir = provider_work_dir(self._staged_datasets_dir, params.staged_dataset_id)
        budget = TransferBudget(
            self._limits,
            lambda: self._report_progress(),
            lambda received, total: self.update_metadata({"bytes_received": received, "bytes_total": total}),
        )
        provider = RoboflowUniverseProvider()
        try:
            if params.api_key is None:
                raise ExecutionErr("Roboflow credentials are missing")
            archive_dir.mkdir(parents=True)
            self.update_message("Resolving Roboflow dataset version")
            try:
                resolved = provider.resolve(params.source, params.api_key, budget)
            finally:
                params.clear_secrets()
            partial = archive_dir / f"{STAGED_ARCHIVE_FILENAME}.part"
            provider.download(resolved, partial, budget, self.update_message)
            self.update_message("Validating Roboflow archive")
            validate_provider_archive(partial, resolved.export_format, budget)
            partial.rename(archive_dir / STAGED_ARCHIVE_FILENAME)
            self.update_message("Publishing staged dataset")
            budget.remaining()
        except ExecutionErr as exc:
            self.update_message(str(exc))
            raise
        except OSError:
            self.update_message("Could not write the Roboflow archive to staging. Check available disk space.")
            raise ExecutionErr("Could not write the Roboflow archive to staging") from None
        finally:
            params.clear_secrets()
