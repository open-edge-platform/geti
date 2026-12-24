# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import socket
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from app.execution.base import ExecutionErr
from app.execution.dataset_import import provider_download
from app.execution.dataset_import.provider_download import TransferBudget, download_archive
from app.settings import ProviderStagingSettings

URL = "https://universe.roboflow.com/archive?signature=private"


def test_roboflow_app_export_host_is_allowed() -> None:
    assert provider_download._connection_target("https://app.roboflow.com/archive?signature=private") == (
        "app.roboflow.com",
        "/archive?signature=private",
    )


def test_redirects_are_validated_before_connecting(tmp_path: Path, monkeypatch) -> None:
    response = MagicMock(status=302)
    response.getheader.return_value = "https://127.0.0.1/archive"
    connection = Mock()
    connection.return_value.getresponse.return_value = response
    monkeypatch.setattr(provider_download, "_PinnedHTTPSConnection", connection)
    with pytest.raises(ExecutionErr, match="unapproved archive URL"):
        download_archive(URL, tmp_path / "dataset.zip.part", TransferBudget(ProviderStagingSettings(), lambda: None))
    assert connection.call_count == 1


def test_tls_dials_the_validated_public_address(monkeypatch) -> None:
    address = ("8.8.8.8", 443)
    records = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address)]
    lookup = Mock(return_value=records)
    raw_socket = Mock()
    tls = Mock()
    monkeypatch.setattr(provider_download.socket, "getaddrinfo", lookup)
    monkeypatch.setattr(provider_download.socket, "socket", Mock(return_value=raw_socket))
    monkeypatch.setattr(provider_download, "create_default_context", Mock(return_value=tls))
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)

    provider_download._PinnedHTTPSConnection("universe.roboflow.com", budget).connect()

    raw_socket.connect.assert_called_once_with(address)
    tls.wrap_socket.assert_called_once_with(raw_socket, server_hostname="universe.roboflow.com")
    assert lookup.call_count == 1

    lookup.return_value = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))]
    with pytest.raises(ExecutionErr, match="disallowed address"):
        provider_download._PinnedHTTPSConnection("universe.roboflow.com", budget).connect()
    assert raw_socket.connect.call_count == 1


def test_streaming_limit_applies_without_content_length(tmp_path: Path, monkeypatch) -> None:
    response = MagicMock(status=200, length=None)
    response.read1.side_effect = [b"one", b"two", b""]
    connection = Mock()
    connection.return_value.getresponse.return_value = response
    monkeypatch.setattr(provider_download, "_PinnedHTTPSConnection", connection)
    budget = TransferBudget(ProviderStagingSettings(max_archive_bytes=4), lambda: None)
    with pytest.raises(ExecutionErr, match="download size limit"):
        download_archive(URL, tmp_path / "dataset.zip.part", budget)


def test_rejects_download_that_cannot_fit_before_reading_body(tmp_path: Path, monkeypatch) -> None:
    response = MagicMock(status=200, length=6)
    connection = Mock()
    connection.return_value.getresponse.return_value = response
    monkeypatch.setattr(provider_download, "_PinnedHTTPSConnection", connection)
    has_space = Mock(return_value=False)
    monkeypatch.setattr(provider_download, "has_storage_space", has_space)
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)

    with pytest.raises(ExecutionErr, match="Insufficient storage space"):
        download_archive(URL, tmp_path / "dataset.zip.part", budget)

    has_space.assert_called_once_with(tmp_path, provider_download._MIN_FREE_BYTES + 6)
    response.read1.assert_not_called()


@pytest.mark.parametrize("length", [None, 6])
def test_stops_writing_when_disk_space_drops_mid_download(tmp_path: Path, monkeypatch, length: int | None) -> None:
    response = MagicMock(status=200, length=length)
    response.read1.side_effect = [b"one", b"two", b""]
    connection = Mock()
    connection.return_value.getresponse.return_value = response
    monkeypatch.setattr(provider_download, "_PinnedHTTPSConnection", connection)
    monkeypatch.setattr(provider_download, "_CHUNK_BYTES", 3)
    monkeypatch.setattr(provider_download, "has_storage_space", Mock(side_effect=[True, False]))
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    destination = tmp_path / "dataset.zip.part"

    with pytest.raises(ExecutionErr, match="Insufficient storage space"):
        download_archive(URL, destination, budget)

    assert destination.read_bytes() == b"one"
    assert connection.call_count == 1


def test_throttle_retries_and_respects_retry_after(tmp_path: Path, monkeypatch) -> None:
    response = MagicMock(status=429)
    response.getheader.return_value = "7"
    connection = Mock()
    connection.return_value.getresponse.return_value = response
    monkeypatch.setattr(provider_download, "_PinnedHTTPSConnection", connection)
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    wait = Mock()
    monkeypatch.setattr(budget, "wait", wait)
    with pytest.raises(ExecutionErr, match="temporarily unavailable"):
        download_archive(URL, tmp_path / "dataset.zip.part", budget)
    assert connection.call_count == 4
    assert [call.args for call in wait.call_args_list] == [(7.0,), (7.0,), (7.0,)]


def test_download_reports_bytes(tmp_path: Path, monkeypatch) -> None:
    response = MagicMock(status=200, length=6)
    response.read1.side_effect = [b"one", b"two", b""]
    connection = Mock()
    connection.return_value.getresponse.return_value = response
    monkeypatch.setattr(provider_download, "_PinnedHTTPSConnection", connection)
    report = Mock()
    budget = TransferBudget(ProviderStagingSettings(), lambda: None, report)

    download_archive(URL, tmp_path / "dataset.zip.part", budget)

    assert [call.args for call in report.call_args_list] == [(0, 6), (3, 6), (6, 6)]
