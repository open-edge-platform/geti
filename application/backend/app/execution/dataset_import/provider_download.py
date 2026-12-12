# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import socket
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from ipaddress import ip_address
from pathlib import Path
from ssl import SSLError, create_default_context
from time import monotonic, sleep
from urllib.parse import urljoin, urlsplit, urlunsplit

from app.execution.base import ExecutionErr
from app.settings import ProviderStagingSettings
from app.utils.storage_space import has_storage_space

_DOWNLOAD_HOSTS = frozenset(
    {
        "api.roboflow.com",
        "app.roboflow.com",
        "cdn.roboflow.com",
        "download.roboflow.com",
        "universe.roboflow.com",
        "storage.googleapis.com",
    }
)
_REDIRECTS = {301, 302, 303, 307, 308}
_CHUNK_BYTES = 1024**2
_MIN_FREE_BYTES = 64 * 1024**2
_RETRIES = 3


class RetryTransfer(Exception):
    def __init__(self, retry_after: str | None = None) -> None:
        self.retry_after = retry_after


class TransferBudget:
    def __init__(
        self,
        limits: ProviderStagingSettings,
        check_cancelled: Callable[[], None],
        report_download: Callable[[int, int | None], None] | None = None,
    ) -> None:
        self.limits = limits
        self._deadline = monotonic() + limits.deadline
        self._check_cancelled = check_cancelled
        self.report_download = report_download or (lambda _received, _total: None)

    def remaining(self) -> float:
        self._check_cancelled()
        remaining = self._deadline - monotonic()
        if remaining <= 0:
            raise ExecutionErr("Roboflow dataset staging exceeded its time limit")
        return remaining

    def wait(self, seconds: float) -> None:
        until = monotonic() + seconds
        while (remaining := until - monotonic()) > 0:
            sleep(min(remaining, self.remaining(), 0.25))


def _retry_delay(retry_after: str | None, backoff: float) -> float:
    if retry_after is not None:
        try:
            if retry_after.isascii() and retry_after.isdecimal():
                return max(backoff, float(retry_after))
            retry_at = parsedate_to_datetime(retry_after).astimezone(UTC)
            return max(backoff, (retry_at - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            pass
    return backoff


def with_transfer_retries[T](operation: Callable[[], T], budget: TransferBudget) -> T:
    """Retry only transient upstream failures, within the original staging deadline."""
    for attempt in range(_RETRIES + 1):
        budget.remaining()
        try:
            return operation()
        except RetryTransfer as err:
            if attempt == _RETRIES:
                raise ExecutionErr("Roboflow is temporarily unavailable. Try staging the dataset again.") from None
            budget.wait(_retry_delay(err.retry_after, 2**attempt))
    raise AssertionError("Unreachable retry state")


class _PinnedHTTPSConnection(HTTPSConnection):
    def __init__(self, host: str, budget: TransferBudget) -> None:
        self._tls = create_default_context()
        self._budget = budget
        super().__init__(host, context=self._tls)

    def connect(self) -> None:
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        for _, _, _, _, address in addresses:
            ip = ip_address(address[0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise ExecutionErr("Roboflow download host resolved to a disallowed address")
        # Dial the validated numeric endpoint while keeping the original TLS hostname and HTTP Host header.
        for family, kind, protocol, _, address in addresses:
            raw = socket.socket(family, kind, protocol)
            try:
                raw.settimeout(min(self._budget.limits.connect_timeout, self._budget.remaining()))
                raw.connect(address)
                self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)
                self.sock.settimeout(min(self._budget.limits.read_timeout, self._budget.remaining()))
                return
            except (SSLError, ExecutionErr):
                raw.close()
                raise
            except OSError:
                raw.close()
        raise RetryTransfer


def _connection_target(url: str) -> tuple[str, str]:
    try:
        if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in url):
            raise ValueError
        parsed = urlsplit(url)
        hostname = parsed.hostname
        if (
            parsed.scheme != "https"
            or hostname is None
            or hostname not in _DOWNLOAD_HOSTS
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError
    except ValueError:
        raise ExecutionErr("Roboflow returned an unapproved archive URL") from None
    return hostname, urlunsplit(("", "", parsed.path or "/", parsed.query, ""))


def _write_response(response: HTTPResponse, destination: Path, budget: TransferBudget) -> None:
    expected = response.length
    limit = budget.limits.max_archive_bytes
    if expected is not None and expected > limit:
        raise ExecutionErr("Roboflow archive exceeds the download size limit")
    with destination.open("wb") as output:
        # Check after truncating any partial archive from a previous attempt.
        if expected is not None and not has_storage_space(destination.parent, expected + _MIN_FREE_BYTES):
            raise ExecutionErr("Insufficient storage space to download the Roboflow archive")
        storage_checked_until = _CHUNK_BYTES if expected is not None else 0
        received = 0
        budget.report_download(received, expected)
        while True:
            budget.remaining()
            try:
                chunk = response.read1(_CHUNK_BYTES)
            except (OSError, HTTPException):
                raise RetryTransfer from None
            if not chunk:
                break
            next_received = received + len(chunk)
            if next_received > limit:
                raise ExecutionErr("Roboflow archive exceeds the download size limit")
            if next_received > storage_checked_until:
                # Recheck once per MiB because other jobs may be writing to the same disk.
                needed = max(_CHUNK_BYTES, (expected or 0) - received)
                if not has_storage_space(destination.parent, needed + _MIN_FREE_BYTES):
                    raise ExecutionErr("Insufficient storage space to download the Roboflow archive")
                storage_checked_until = received + _CHUNK_BYTES
            output.write(chunk)
            received = next_received
            budget.report_download(received, expected)
        if expected is not None and received != expected:
            raise RetryTransfer


def _download(url: str, destination: Path, budget: TransferBudget) -> None:
    for _ in range(6):
        budget.remaining()
        host, target = _connection_target(url)
        with closing(_PinnedHTTPSConnection(host, budget)) as connection:
            try:
                connection.request("GET", target, headers={"Accept-Encoding": "identity"})
                response = connection.getresponse()
            except SSLError:
                raise ExecutionErr("Could not verify the Roboflow archive server") from None
            except (OSError, HTTPException):
                raise RetryTransfer from None
            with response:
                if response.status in _REDIRECTS and (location := response.getheader("Location")):
                    try:
                        url = urljoin(url, location)
                    except ValueError:
                        raise ExecutionErr("Roboflow returned an invalid archive redirect") from None
                    continue
                if response.status == 429 or 500 <= response.status <= 599:
                    raise RetryTransfer(response.getheader("Retry-After"))
                if response.status != 200:
                    raise ExecutionErr("Roboflow did not provide the requested archive")
                _write_response(response, destination, budget)
                return
    raise ExecutionErr("Roboflow archive exceeded the redirect limit")


def download_archive(url: str, destination: Path, budget: TransferBudget) -> None:
    """Stream an archive over a verified, unauthenticated connection."""
    with_transfer_retries(lambda: _download(url, destination, budget), budget)
