# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from os import devnull
from pathlib import Path
from threading import Thread
from time import monotonic
from typing import Literal
from urllib.parse import quote

from pydantic import SecretStr
from roboflow import Roboflow
from roboflow.adapters import rfapi
from roboflow.adapters.rfapi import RoboflowError, get_version_export

from app.execution.base import ExecutionErr
from app.models.dataset_provider import RoboflowUniverseSource

from .provider_download import RetryTransfer, TransferBudget, _retry_delay, download_archive, with_transfer_retries

ExportFormat = Literal["coco", "coco-segmentation", "folder"]
_FORMATS: dict[str, ExportFormat] = {
    "object-detection": "coco",
    "instance-segmentation": "coco-segmentation",
    "classification": "folder",
}


@dataclass
class ResolvedDataset:
    source: RoboflowUniverseSource
    export_format: ExportFormat
    api_key: SecretStr | None = field(repr=False)


@contextmanager
def _sdk_http(on_pending: Callable[[str | None], None] | None) -> Iterator[None]:
    get, post = rfapi.http.get, rfapi.http.post

    def get_with_status(*args, **kwargs):
        response = get(*args, **kwargs)
        if response.status_code == 429 or 500 <= response.status_code <= 599:
            raise RetryTransfer(response.headers.get("Retry-After"))
        if response.status_code >= 400:
            raise RoboflowError("Roboflow request failed", status_code=response.status_code)
        if response.status_code == 202 and on_pending is not None:
            on_pending(response.headers.get("Retry-After"))
        return response

    def post_with_status(*args, **kwargs):
        response = post(*args, **kwargs)
        if response.status_code == 429 or 500 <= response.status_code <= 599:
            raise RetryTransfer(response.headers.get("Retry-After"))
        return response

    rfapi.http.get, rfapi.http.post = get_with_status, post_with_status
    try:
        yield
    finally:
        rfapi.http.get, rfapi.http.post = get, post


def _call_sdk[T](
    operation: Callable[[], T],
    budget: TransferBudget,
    *,
    polling_export: bool = False,
    on_pending: Callable[[str | None], None] | None = None,
) -> T:
    # The locked SDK does not accept a timeout or session for these calls. A timed-out call is
    # abandoned with its worker process; do not start another SDK call in the same process.
    deadline = monotonic() + min(budget.remaining(), budget.limits.connect_timeout + budget.limits.read_timeout)
    result = Future[T]()

    def run() -> None:
        previous_log_threshold = logging.root.manager.disable
        try:
            # Requests/urllib3 debug logs can include the SDK's authenticated query string.
            logging.disable(logging.CRITICAL)
            try:
                with (
                    _sdk_http(on_pending),
                    open(devnull, "w", encoding="utf-8") as sink,
                    redirect_stdout(sink),
                    redirect_stderr(sink),
                ):
                    value = operation()
            finally:
                logging.disable(previous_log_threshold)
        except RetryTransfer as err:
            result.set_exception(err)
        except RoboflowError as err:
            status = err.status_code
            # shortcut: Retry ambiguous export errors until the SDK exposes their status.
            if status == 429 or (status is None and polling_export) or (status is not None and 500 <= status <= 599):
                result.set_exception(RetryTransfer())
            else:
                result.set_exception(ExecutionErr("Could not access the requested Roboflow dataset version"))
        except OSError:
            result.set_exception(RetryTransfer())
        except Exception:
            result.set_exception(ExecutionErr("Could not access the requested Roboflow dataset version"))
        else:
            result.set_result(value)

    Thread(target=run, daemon=True).start()
    while not result.done():
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ExecutionErr("Roboflow did not respond in time")
        budget.wait(min(0.1, remaining))
    budget.remaining()
    return result.result()


class RoboflowUniverseProvider:
    def resolve(
        self, source: RoboflowUniverseSource, credentials: SecretStr, budget: TransferBudget
    ) -> ResolvedDataset:
        def lookup() -> tuple[str, bool]:
            key = quote(credentials.get_secret_value(), safe="")
            project = Roboflow(api_key=key).workspace(source.workspace).project(source.project)
            version = project.version(source.version)
            if str(version.version) != str(source.version):
                raise ValueError("Unexpected dataset version")
            return project.type, project.multilabel

        task, multilabel = with_transfer_retries(lambda: _call_sdk(lookup, budget), budget)
        export_format = _FORMATS.get(task)
        if export_format is None or (task == "classification" and multilabel):
            raise ExecutionErr(
                "Roboflow staging supports detection, instance segmentation and single-label classification"
            )
        return ResolvedDataset(source, export_format, credentials)

    def download(
        self, resolved: ResolvedDataset, destination: Path, budget: TransferBudget, report: Callable[[str], None]
    ) -> None:
        def fetch_export() -> dict:
            if resolved.api_key is None:
                raise ExecutionErr("Roboflow credentials are missing")
            return get_version_export(
                quote(resolved.api_key.get_secret_value(), safe=""),
                resolved.source.workspace,
                resolved.source.project,
                str(resolved.source.version),
                resolved.export_format,
            )

        retry_after: str | None = None

        def remember_retry_after(value: str | None) -> None:
            nonlocal retry_after
            retry_after = value

        report("Preparing Roboflow export")
        try:
            while True:
                retry_after = None
                export = with_transfer_retries(
                    lambda: _call_sdk(fetch_export, budget, polling_export=True, on_pending=remember_retry_after),
                    budget,
                )
                if not isinstance(export, dict):
                    raise ExecutionErr("Roboflow returned an invalid export status")
                if export.get("ready") is not False:
                    break
                budget.wait(_retry_delay(retry_after, 2))
            export_info = export.get("export")
            link = export_info.get("link") if isinstance(export_info, dict) else None
            if not isinstance(link, str) or not link:
                raise ExecutionErr("Roboflow did not return an archive link")
        finally:
            resolved.api_key = None
        report("Downloading Roboflow dataset")
        download_archive(link, destination, budget)
