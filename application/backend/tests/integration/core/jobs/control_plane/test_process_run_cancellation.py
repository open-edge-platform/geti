# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import asyncio
import os
import time
from collections.abc import Callable
from functools import partial, partialmethod
from unittest.mock import patch
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.core.jobs.control_plane import JobController, JobQueue
from app.core.jobs.exec import ProcessRun, ProcessRunnerFactory
from app.core.jobs.models import JobStatus, JobType
from app.core.run import ExecutionContext, RunnableFactory
from app.execution.builders import build_stage_dataset_from_provider
from app.models import Task, TaskType, TrainingJob, TrainingJobParams
from app.models.dataset_provider import RoboflowUniverseSource
from app.models.jobs.stage_dataset_from_provider_job import StageDatasetFromProviderJob, StageDatasetFromProviderParams
from app.models.system import DeviceInfo, DeviceType
from app.services.job_hooks import finalize_training_job
from app.settings import ProviderStagingSettings
from app.utils.provider_staging import provider_work_dir


class UnresponsiveTraining:
    """Reports progress once, then blocks without reporting, so the cancel flag is never observed."""

    def run(self, ctx: ExecutionContext) -> None:
        ctx.report("training", 10.0, None)
        time.sleep(60)


class UnresponsiveProvider:
    def __init__(self, workspace):
        self.workspace = workspace

    def run(self, ctx: ExecutionContext) -> None:
        self.workspace.mkdir(parents=True)
        (self.workspace / "dataset.zip.part").write_bytes(b"partial archive")
        ctx.report("blocked provider", 0.0, None)
        time.sleep(60)


class CrashingProvider:
    def __init__(self, staging_dir):
        self.staging_dir = staging_dir

    def run(self, ctx: ExecutionContext) -> None:
        params = StageDatasetFromProviderParams.model_validate_json(ctx.payload)
        workspace = provider_work_dir(self.staging_dir, params.staged_dataset_id)
        workspace.mkdir(parents=True)
        (workspace / "dataset.zip.part").write_bytes(b"partial archive")
        os._exit(1)


async def _wait_until(predicate: Callable[[], bool], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError
        await asyncio.sleep(0.1)


@pytest.mark.asyncio
async def test_force_killed_cancelled_training_runs_completion_hook(tmp_path, monkeypatch):
    """A training that ignores cancellation is terminated, and its workspace and status are still reconciled."""
    monkeypatch.setattr(ProcessRun, "stop", partialmethod(ProcessRun.stop, graceful_timeout=1.0))
    data_dir, log_dir = tmp_path / "data", tmp_path / "logs"
    data_dir.mkdir()
    log_dir.mkdir()
    job_id, project_id = uuid4(), uuid4()
    job = TrainingJob(
        id=job_id,
        project_id=project_id,
        log_dir=log_dir,
        data_dir=data_dir,
        params=TrainingJobParams(
            device=DeviceInfo(type=DeviceType.CPU, name="cpu", memory=0, index=None),
            model_architecture_id="test_arch",
            model_architecture_name="Test Arch",
            task=Task(task_type=TaskType.CLASSIFICATION),
            job_id=job_id,
            project_id=project_id,
        ),
    )
    workspace = data_dir / f"getitune-workspace-{job.params.model_id}"
    workspace.mkdir()
    runnables = RunnableFactory()
    runnables.register(JobType.TRAIN, UnresponsiveTraining)
    queue = JobQueue()
    controller = JobController(
        queue,
        ProcessRunnerFactory(runnables),
        max_parallel_jobs=1,
        completion_hooks={JobType.TRAIN: finalize_training_job},
    )

    with patch("app.services.job_hooks.training._reconcile_stuck_training_status") as reconcile:
        await controller.start()
        try:
            await queue.submit(job)
            await _wait_until(lambda: job.progress >= 10.0, timeout=120)
            queue.cancel(job.id)
            await _wait_until(lambda: job.status >= JobStatus.DONE, timeout=60)
        finally:
            await controller.stop()

    assert job.status == JobStatus.CANCELLED
    reconcile.assert_called_once()
    assert not workspace.exists()


def _provider_job(tmp_path, *, key: SecretStr | None = None) -> StageDatasetFromProviderJob:
    return StageDatasetFromProviderJob(
        id=uuid4(),
        staged_datasets_dir=tmp_path,
        params=StageDatasetFromProviderParams(
            staged_dataset_id=uuid4(),
            source=RoboflowUniverseSource(provider="roboflow_universe", workspace="test", project="test", version=1),
            api_key=key,
        ),
    )


@pytest.mark.asyncio
async def test_cancelling_blocked_provider_terminates_worker_and_cleans_files(tmp_path, monkeypatch):
    monkeypatch.setattr(ProcessRun, "stop", partialmethod(ProcessRun.stop, graceful_timeout=1.0))
    job = _provider_job(tmp_path, key=SecretStr("test-private-key"))
    workspace = provider_work_dir(tmp_path, job.params.staged_dataset_id)
    runnables = RunnableFactory()
    runnables.register(job.job_type, partial(UnresponsiveProvider, workspace))
    queue = JobQueue()
    controller = JobController(queue, ProcessRunnerFactory(runnables), max_parallel_jobs=1)
    await controller.start()
    try:
        await queue.submit(job)
        await _wait_until(lambda: job.message == "blocked provider", timeout=15)
        assert workspace.is_dir()
        queue.cancel(job.id)
        await _wait_until(lambda: job.status == JobStatus.CANCELLED, timeout=15)
    finally:
        await controller.stop()

    assert job.params.api_key is None
    assert not workspace.exists()


@pytest.mark.asyncio
async def test_crashed_provider_worker_releases_capacity_and_cleans_files(tmp_path):
    job = _provider_job(tmp_path, key=SecretStr("test-private-key"))
    workspace = provider_work_dir(tmp_path, job.params.staged_dataset_id)
    next_job = _provider_job(tmp_path, key=SecretStr("test-private-key"))
    runnables = RunnableFactory()
    runnables.register(job.job_type, partial(CrashingProvider, tmp_path))
    queue = JobQueue()
    controller = JobController(queue, ProcessRunnerFactory(runnables), max_parallel_jobs=1)
    await controller.start()
    try:
        await queue.submit(job)
        await _wait_until(lambda: job.status == JobStatus.FAILED, timeout=30)
        await queue.submit(next_job)
        await _wait_until(lambda: next_job.status == JobStatus.FAILED, timeout=30)
    finally:
        await controller.stop()

    assert job.params.api_key is None
    assert next_job.params.api_key is None
    assert not workspace.exists()
    assert not provider_work_dir(tmp_path, next_job.params.staged_dataset_id).exists()


@pytest.mark.asyncio
async def test_spawned_worker_loads_roboflow_builder(tmp_path):
    job = _provider_job(tmp_path)
    runnables = RunnableFactory()
    runnables.register(
        job.job_type,
        partial(build_stage_dataset_from_provider, staged_datasets_dir=tmp_path, limits=ProviderStagingSettings()),
    )
    queue = JobQueue()
    controller = JobController(queue, ProcessRunnerFactory(runnables), max_parallel_jobs=1)
    await controller.start()
    try:
        await queue.submit(job)
        await _wait_until(lambda: job.status == JobStatus.FAILED, timeout=30)
    finally:
        await controller.stop()

    assert job.message == "Roboflow credentials are missing"
