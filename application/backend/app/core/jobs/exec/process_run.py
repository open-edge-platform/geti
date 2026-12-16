# Copyright (C) 2025 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Process-based job runner for executing jobs in isolated child processes.

This module provides the `ProcessRun` class, which manages the lifecycle of a child process
for job execution, including inter-process communication (IPC) and event translation.
It also includes a factory for creating process runners and the process entrypoint logic.

Classes:
    ProcessRun: Manages a child process for job execution and event streaming.
    ProcessRunnerFactory: Factory for creating `ProcessRun` instances.
Functions:
    _entrypoint: Entrypoint for the child process, executes the job and sends events.
"""

import asyncio
import contextlib
import multiprocessing as mp
from collections.abc import Iterator, Mapping
from multiprocessing.connection import Connection
from multiprocessing.context import SpawnProcess
from multiprocessing.synchronize import Event
from time import monotonic
from typing import Any

from loguru import logger

from app.core.jobs.models import Done, ExecutionEvent, Failed, Job, JobType
from app.core.logging import LogConfig, logging_ctx
from app.core.run import ExecutionContext, RunnableFactory, Runner
from app.settings import get_settings

from .exceptions import CancelledExc


class ProcessRun:
    """
    Manages a child process for job execution and streams domain events to the caller.

    Args:
        ctx (mp.context.SpawnContext): Multiprocessing context for process & IPC.
        runnable_factory (RunnableFactory): Factory to create runnable job instances.
        job (Job): Job specification.
        timeout (float | None): Maximum elapsed worker runtime, including blocking calls.
    """

    def __init__(
        self, ctx: mp.context.SpawnContext, runnable_factory: RunnableFactory, job: Job, timeout: float | None = None
    ):
        self._ctx = ctx
        self._runnable_factory = runnable_factory
        self._job = job
        self._parent, self._child = ctx.Pipe(duplex=False)
        self._cancel = ctx.Event()
        self._proc: SpawnProcess | None = None
        self._timeout = timeout
        self._deadline: float | None = None

    def start(self) -> "ProcessRun":
        params = self._job.params
        try:
            process = self._ctx.Process(
                target=_entrypoint,
                args=(
                    self._runnable_factory,
                    self._job.job_type,
                    self._job.log_file,
                    params.to_ipc_json(),
                    self._child,
                    self._cancel,
                    params.confidential,
                ),
                name=f"job-{self._job.job_type}-{self._job.id}",
            )
            process.start()
            self._proc = process
            if self._timeout is not None:
                self._deadline = monotonic() + self._timeout
        except Exception:
            self._parent.close()
            raise
        finally:
            params.clear_secrets()
            self._child.close()
        return self

    def events(self) -> Iterator[ExecutionEvent]:
        """Blocking iterator; the control plane decides how to multiplex."""
        try:
            while True:
                if (
                    self._deadline is not None
                    and not self._cancel.is_set()
                    and not self._parent.poll(max(0, self._deadline - monotonic()))
                    and not self._cancel.is_set()
                ):
                    if self._proc is not None:
                        with contextlib.suppress(ProcessLookupError):
                            self._proc.kill()
                        self._proc.join()
                    yield Failed("The job exceeded its time limit")
                    return
                msg = self._parent.recv()  # blocks
                yield msg
        except (EOFError, BrokenPipeError):
            # Child exited; infer outcome
            code = self._proc.exitcode if self._proc else 1
            yield Done() if code == 0 else Failed(f"process exit {code}")
        finally:
            self._parent.close()

    async def stop(self, graceful_timeout: float = 30.0, term_timeout: float = 15.0, kill_timeout: float = 1.0) -> None:
        """
        Stop the process with graceful degradation.

        Args:
            graceful_timeout: How long to wait for graceful shutdown (seconds)
            term_timeout: How long to wait after SIGTERM (seconds)
            kill_timeout: How long to wait after SIGKILL (seconds)
        """
        if self._proc is None:
            return

        # Request graceful shutdown
        self._cancel.set()
        await asyncio.to_thread(self._proc.join, timeout=graceful_timeout)
        if not self._proc.is_alive():
            logger.debug("Process {} stopped gracefully", self._proc.name)
            return

        # Try SIGTERM
        self._proc.terminate()
        await asyncio.to_thread(self._proc.join, timeout=term_timeout)
        if not self._proc.is_alive():
            logger.debug("Process {} terminated gracefully", self._proc.name)
            return

        # Last resort: SIGKILL
        logger.warning("Force killing process {}", self._proc.name)
        self._proc.kill()
        await asyncio.to_thread(self._proc.join, timeout=kill_timeout)
        if self._proc.is_alive():
            logger.error("Process {} doesn't respond to SIGKILL", self._proc.name)


def _entrypoint(
    get_runnable: RunnableFactory,
    job_type: str,
    log_file: str,
    payload: str,
    conn: Connection,
    cancel_event: Event,
    confidential: bool,
) -> None:
    """
    Entrypoint for the child process.

    Executes the job, sends execution events to the parent process, and handles cancellation.

    Args:
        get_runnable (RunnableFactory): Factory to create runnable job instance.
        job_type (str): Type of job to execute.
        log_file (str): Log file path for job logging.
        payload (str): Serialized job parameters.
        conn (Connection): IPC connection to parent process.
        cancel_event (Event): Event to signal cancellation.
        confidential (bool): Whether the payload and exception details may contain credentials.
    """
    import traceback

    from app.core.jobs.models import Cancelled, Done, Failed, Progress

    def report(msg: str, p: float, metadata: dict[str, Any] | None = None) -> None:
        if cancel_event.is_set():
            raise CancelledExc
        if msg or p or metadata:
            conn.send(Progress(message=msg, value=p, metadata=metadata))

    try:
        if confidential:
            # Only the job sink filters records that may contain exception details.
            logger.remove()
        runnable = get_runnable(JobType(job_type))
        with logging_ctx(
            LogConfig(log_folder=str(get_settings().job_dir), log_file=log_file),
            include_exceptions=not confidential,
        ):
            ctx = ExecutionContext(payload=payload, report=report, confidential=confidential)
            del payload
            runnable.run(ctx)
        conn.send(Done())
    except CancelledExc:
        conn.send(Cancelled())
    except Exception:
        conn.send(Failed("Job execution failed" if confidential else traceback.format_exc()))
    finally:
        with contextlib.suppress(Exception):
            conn.close()


class ProcessRunnerFactory:
    """
    Factory for creating process-based job runners.

    Args:
        runnable_factory (RunnableFactory): Factory to create runnable job instances.

    Methods:
        for_job(job: Job) -> Runner[Job, ExecutionEvent]: Create a ProcessRun instance for the given job.
    """

    def __init__(self, runnable_factory: RunnableFactory, timeouts: Mapping[JobType, float] | None = None) -> None:
        # consider using native context for python 3.14 due to upgrade to 'fork_server' model
        self._ctx = mp.get_context("spawn")
        self._runnable_factory = runnable_factory
        self._timeouts = timeouts or {}

    def for_job(self, job: Job) -> Runner[Job, ExecutionEvent]:
        """
        Create a ProcessRun instance for the given job.

        Args:
            job (Job): Job specification.

        Returns:
            Runner[Job, ExecutionEvent]: Process-based job runner.
        """
        return ProcessRun(self._ctx, self._runnable_factory, job, timeout=self._timeouts.get(job.job_type))
