# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import asyncio
import multiprocessing as mp
from multiprocessing.context import SpawnProcess
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from loguru import logger
from pydantic import FieldSerializationInfo, SecretStr, field_serializer

from app.api.routers.jobs import router
from app.core.jobs.control_plane import CancellationResult, JobController, JobQueue
from app.core.jobs.exec import ProcessRun, ProcessRunnerFactory
from app.core.jobs.models import JobStatus, JobType
from app.core.run import RunnableFactory
from app.execution.base import Execution, ExecutionErr, step
from app.models.jobs import PrepareDatasetForImportJob, PrepareDatasetForImportJobParams

CREDENTIAL = 'test-only "credential"'
SIGNED_URL = "https://example.invalid/archive?signature=test-only-signature"


class ConfidentialParams(PrepareDatasetForImportJobParams):
    confidential: ClassVar[bool] = True
    api_key: SecretStr | None
    fail: bool = False

    @field_serializer("api_key", when_used="json")
    def serialize_api_key(self, value: SecretStr | None, info: FieldSerializationInfo) -> str | None:
        if value is None:
            return None
        if (info.context or {}).get("reveal_secrets"):
            return value.get_secret_value()
        return str(value)

    def clear_secrets(self) -> None:
        self.api_key = None


class ConfidentialRunnable(Execution[ConfidentialParams]):
    params_type = ConfidentialParams

    def execute(self, params: ConfidentialParams) -> None:
        if params.api_key is None or params.api_key.get_secret_value() != CREDENTIAL:
            raise ValueError("Worker did not receive the credential")
        self.update_message("Credential received")
        if params.fail:
            self._download(params.api_key.get_secret_value())

    @step("Download test archive")
    def _download(self, credential: str) -> None:
        try:
            raise ValueError(credential)
        except ValueError as exc:
            logger.exception("Download failed for {}", SIGNED_URL)
            raise ExecutionErr(SIGNED_URL) from exc


def confidential_job(*, fail: bool = False) -> tuple[PrepareDatasetForImportJob, ConfidentialParams]:
    params = ConfidentialParams(staged_dataset_id=uuid4(), api_key=SecretStr(CREDENTIAL), fail=fail)
    return PrepareDatasetForImportJob(id=uuid4(), params=params), params


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_confidential_job_uses_spawn_without_exposing_credentials(fail, tmp_path, monkeypatch, capfd):
    monkeypatch.setenv("JOB_DIR", str(tmp_path))
    queue = JobQueue()
    runnables = RunnableFactory()
    runnables.register(JobType.PREPARE_DATASET_FOR_IMPORT, ConfidentialRunnable)
    controller = JobController(queue, ProcessRunnerFactory(runnables), max_parallel_jobs=1)
    job, params = confidential_job(fail=fail)
    assert params.model_dump(mode="json")["api_key"] == "**********"
    assert isinstance(params.model_dump()["api_key"], SecretStr)

    app = FastAPI()
    app.include_router(router)
    app.state.job_queue = queue
    app.state.settings = SimpleNamespace(job_dir=tmp_path)
    url = f"/api/jobs/{job.id}"

    await queue.submit(job)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        pending = await client.get(url)
        assert pending.status_code == 200
        assert pending.json()["status"] == "PENDING"
        assert "api_key" not in pending.text

        await asyncio.wait_for(controller._run_job(job), timeout=40)

        for path in ("/api/jobs", url, f"{url}/status", f"{url}/logs", f"{url}/logs?format=text"):
            response = await asyncio.wait_for(client.get(path), timeout=5)
            assert response.status_code == 200
            assert "api_key" not in response.text
            assert "test-only" not in response.text, path

    assert job.message == ("Job execution failed" if fail else "Credential received")
    assert job.status == (JobStatus.FAILED if fail else JobStatus.DONE)
    assert job.error == ("Job execution failed" if fail else None)
    assert params.api_key is None
    log_text = (tmp_path / job.log_file).read_text(encoding="utf-8")
    assert "Credential received" in log_text
    if fail:
        assert "Job execution failed" in log_text
    output = capfd.readouterr()
    assert "test-only" not in log_text + output.out + output.err


def test_ipc_keeps_credentials_masked_without_confidential_opt_in(monkeypatch):
    _, params = confidential_job()
    monkeypatch.setattr(ConfidentialParams, "confidential", False)

    assert params.to_ipc_json() == params.model_dump_json()


def test_process_start_releases_credentials_after_spawn(monkeypatch):
    job, params = confidential_job()
    runner = ProcessRun(mp.get_context("spawn"), RunnableFactory(), job)

    def start(_process):
        assert params.api_key == SecretStr(CREDENTIAL)

    monkeypatch.setattr(SpawnProcess, "start", start)
    try:
        runner.start()
        assert params.api_key is None
    finally:
        runner._parent.close()


@pytest.mark.asyncio
async def test_pending_cancellation_releases_credentials():
    queue = JobQueue()
    job, params = confidential_job()
    await queue.submit(job)

    assert queue.cancel(job.id) == (job, CancellationResult.PENDING_CANCELLED)
    assert params.api_key is None
    assert job.started_at is None


@pytest.mark.asyncio
async def test_cancelled_submission_releases_credentials():
    queue = JobQueue()
    job, params = confidential_job()
    async with queue._lock:
        submission = asyncio.create_task(queue.submit(job))
        await asyncio.sleep(0)
        submission.cancel()
        with pytest.raises(asyncio.CancelledError):
            await submission

    assert params.api_key is None
    assert queue.get(job.id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_point", ["runner", "spawn"])
async def test_failed_start_releases_credentials_and_reports_safe_error(failure_point, capfd, monkeypatch):
    queue = JobQueue()
    job, params = confidential_job()
    on_complete = Mock()
    monkeypatch.setattr(type(job), "on_complete", on_complete)
    runner = ProcessRun(mp.get_context("spawn"), RunnableFactory(), job)
    failure = RuntimeError(CREDENTIAL)
    factory = Mock()
    if failure_point == "runner":
        factory.for_job.side_effect = failure
    else:
        factory.for_job.return_value = runner
        monkeypatch.setattr(SpawnProcess, "start", Mock(side_effect=failure))
    await queue.submit(job)

    await JobController(queue, factory, max_parallel_jobs=1)._run_job(job)

    assert job.status == JobStatus.FAILED
    assert job.error == "Failed to start the job"
    assert params.api_key is None
    if failure_point == "spawn":
        assert job.started_at is not None
        on_complete.assert_called_once_with()
        assert runner._parent.closed
        assert runner._child.closed
    else:
        assert job.started_at is None
        on_complete.assert_not_called()
    output = capfd.readouterr()
    assert "test-only" not in output.out + output.err
