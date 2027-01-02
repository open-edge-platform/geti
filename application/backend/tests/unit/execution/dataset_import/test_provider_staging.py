# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import stat
import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
from pydantic import SecretStr
from roboflow.adapters import rfapi

from app.core.jobs.models import JobStatus
from app.execution.base import ExecutionErr
from app.execution.dataset_import import provider_archive, roboflow_provider
from app.execution.dataset_import.provider_archive import validate_provider_archive
from app.execution.dataset_import.provider_download import TransferBudget
from app.execution.dataset_import.roboflow_provider import RoboflowUniverseProvider
from app.execution.dataset_import.stage_from_provider import StageDatasetFromProvider
from app.models.dataset_provider import RoboflowUniverseSource
from app.models.jobs.stage_dataset_from_provider_job import StageDatasetFromProviderJob, StageDatasetFromProviderParams
from app.services.staged_dataset_service import StagedDatasetService
from app.settings import ProviderStagingSettings
from app.utils.provider_staging import STAGED_ARCHIVE_FILENAME, provider_work_dir

SOURCE = RoboflowUniverseSource(provider="roboflow_universe", workspace="vision-lab", project="roads", version=3)


@pytest.fixture
def job(tmp_path: Path) -> StageDatasetFromProviderJob:
    return StageDatasetFromProviderJob(
        id=uuid4(),
        staged_datasets_dir=tmp_path,
        params=StageDatasetFromProviderParams(staged_dataset_id=uuid4(), source=SOURCE, api_key=SecretStr("private")),
    )


@pytest.mark.parametrize("cancel", [False, True])
def test_publication_lifecycle(job: StageDatasetFromProviderJob, monkeypatch, cancel: bool) -> None:
    staging = StagedDatasetService(job.staged_datasets_dir)
    staged_id = job.params.staged_dataset_id

    def download(resolved, destination, budget, report):
        assert staging.find_by_id(staged_id) is None
        with ZipFile(destination, "w") as zipped:
            zipped.writestr("train/cat/image.jpg", b"image data")

    monkeypatch.setattr(
        RoboflowUniverseProvider,
        "resolve",
        lambda _, source, key, budget: roboflow_provider.ResolvedDataset(source, "folder", key),
    )
    monkeypatch.setattr(RoboflowUniverseProvider, "download", staticmethod(download))
    stage = StageDatasetFromProvider(job.staged_datasets_dir, ProviderStagingSettings())
    job.start()
    stage.execute(job.params)
    assert job.params.api_key is None
    assert staging.find_by_id(staged_id) is None
    if cancel:
        job.cancelling()
    job.finish()
    assert job.status == (JobStatus.CANCELLED if cancel else JobStatus.DONE)
    assert (staging.find_by_id(staged_id) is None) == cancel
    if not cancel:
        published = job.staged_datasets_dir / str(staged_id)
        assert {entry.name for entry in published.iterdir()} == {STAGED_ARCHIVE_FILENAME}
    assert not provider_work_dir(job.staged_datasets_dir, staged_id).exists()


def test_publication_preserves_an_existing_staged_dataset(job: StageDatasetFromProviderJob) -> None:
    work_dir = provider_work_dir(job.staged_datasets_dir, job.params.staged_dataset_id)
    work_dir.mkdir(parents=True)
    (work_dir / STAGED_ARCHIVE_FILENAME).write_bytes(b"new archive")
    destination = job.staged_datasets_dir / str(job.params.staged_dataset_id)
    destination.mkdir()
    existing_archive = destination / STAGED_ARCHIVE_FILENAME
    existing_archive.write_bytes(b"original archive")
    job.start()

    job.finish()

    assert job.status == JobStatus.FAILED
    assert existing_archive.read_bytes() == b"original archive"
    assert not work_dir.exists()


@pytest.mark.parametrize(
    "unsafe",
    ["train/../outside.jpg", "train/CAT/other.jpg", "train/cat/NUL.jpg", "C:/train/file.jpg", "train\\cat\\file.jpg"],
)
def test_reject_unsafe_or_colliding_paths(tmp_path: Path, unsafe: str) -> None:
    archive = tmp_path / "dataset.zip"
    portable_name = unsafe.replace("\\", "/")
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("train/cat/image.jpg", b"image")
        zipped.writestr(portable_name, b"outside")
    if portable_name != unsafe:
        archive.write_bytes(archive.read_bytes().replace(portable_name.encode(), unsafe.encode()))
    with pytest.raises(ExecutionErr, match="path"):
        validate_provider_archive(archive, "folder", TransferBudget(ProviderStagingSettings(), lambda: None))


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"max_members": 1}, "number of entries"),
        ({"max_central_directory_bytes": 64}, "central directory exceeds"),
        ({"max_extracted_bytes": 100}, "extracted size limit"),
        ({"max_compression_ratio": 2}, "compression ratio limit"),
    ],
)
def test_zip_limits(tmp_path: Path, settings: dict, expected: str) -> None:
    archive = tmp_path / "dataset.zip"
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as zipped:
        zipped.writestr("train/cat/image.jpg", b"a" * 10_000)
        zipped.writestr("README.dataset.txt", "readme")
    with pytest.raises(ExecutionErr, match=expected):
        validate_provider_archive(archive, "folder", TransferBudget(ProviderStagingSettings(**settings), lambda: None))


def test_reject_zip_link_and_crc_failure(tmp_path: Path) -> None:
    archive = tmp_path / "dataset.zip"
    with ZipFile(archive, "w") as zipped:
        link = ZipInfo("train/cat/image.jpg")
        link.create_system = 3
        link.external_attr = stat.S_IFLNK << 16
        zipped.writestr(link, "elsewhere")
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    with pytest.raises(ExecutionErr, match="unsupported ZIP entry"):
        validate_provider_archive(archive, "folder", budget)
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("train/cat/image.jpg", b"original bytes")
    archive.write_bytes(archive.read_bytes().replace(b"original bytes", b"modified bytes"))
    with pytest.raises(ExecutionErr, match="invalid or damaged"):
        validate_provider_archive(archive, "folder", budget)


def test_archive_expansion_must_fit_on_staging_filesystem(tmp_path: Path, monkeypatch) -> None:
    archive = tmp_path / "dataset.zip"
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("train/cat/image.jpg", b"image data")
    space = Mock(return_value=False)
    monkeypatch.setattr(provider_archive, "has_storage_space", space)
    with pytest.raises(ExecutionErr, match="Insufficient storage space"):
        validate_provider_archive(archive, "folder", TransferBudget(ProviderStagingSettings(), lambda: None))
    space.assert_called_once_with(tmp_path, len(b"image data"))


def test_reject_reserved_class_name(tmp_path: Path) -> None:
    archive = tmp_path / "dataset.zip"
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("train/_UNANNOTATED/image.jpg", b"image")
    with pytest.raises(ExecutionErr, match="reserved class name"):
        validate_provider_archive(archive, "folder", TransferBudget(ProviderStagingSettings(), lambda: None))


def test_reject_inconsistent_coco_categories_across_splits(tmp_path: Path) -> None:
    archive = tmp_path / "dataset.zip"
    annotations = {
        "images": [{"id": 1, "file_name": "image.jpg"}],
        "annotations": [{"id": 1, "image_id": 1, "category_id": 7, "bbox": [1, 1, 5, 5]}],
    }
    cat = {"id": 7, "name": "cat"}
    with ZipFile(archive, "w") as zipped:
        for split, categories in (("train", [{"id": 1, "name": "dog"}, cat]), ("valid", [cat])):
            zipped.writestr(f"{split}/image.jpg", b"image")
            zipped.writestr(f"{split}/_annotations.coco.json", json.dumps({**annotations, "categories": categories}))
    with pytest.raises(ExecutionErr, match="inconsistent COCO categories"):
        validate_provider_archive(archive, "coco", TransferBudget(ProviderStagingSettings(), lambda: None))


@pytest.mark.parametrize(
    ("filename", "segmentation", "iscrowd", "error"),
    [
        ("image.jpg", [[0, 0, 1, 0, 1, 1]], 0, None),
        ("../image.jpg", [[0, 0, 1, 0, 1, 1]], 0, "unsafe file path"),
        ("image.jpg", [[0, 0, 1, 0, 1, 1], [3, 3, 4, 3, 4, 4]], 0, "one polygon"),
        ("image.jpg", {"counts": [1, 0]}, 0, "one polygon"),
        ("image.jpg", {"counts": [1, 0]}, 1, "unsupported COCO annotation geometry"),
    ],
)
def test_verify_coco_references_and_geometry(
    tmp_path: Path, filename: str, segmentation, iscrowd: int, error: str | None
) -> None:
    archive = tmp_path / "dataset.zip"
    annotations = {
        "images": [{"id": 1, "file_name": filename}],
        "categories": [{"id": 1, "name": "sign"}],
        "annotations": [
            {
                "id": 1,
                "image_id": 1,
                "category_id": 1,
                "segmentation": segmentation,
                "iscrowd": iscrowd,
                "bbox": [0, 0, 1, 1],
            }
        ],
    }
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("train/image.jpg", b"image")
        zipped.writestr("train/_annotations.coco.json", json.dumps(annotations))
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    if error:
        with pytest.raises(ExecutionErr, match=error):
            validate_provider_archive(archive, "coco-segmentation", budget)
    else:
        validate_provider_archive(archive, "coco-segmentation", budget)


@pytest.mark.parametrize("status", [429, 503])
def test_sdk_pending_export_and_transient_failure(tmp_path: Path, monkeypatch, capsys, status: int) -> None:
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    wait = Mock()
    monkeypatch.setattr(budget, "wait", wait)
    unexpected_secret = "private-sentinel"
    sdk = Mock()
    project = sdk.return_value.workspace.return_value.project.return_value
    project.type = "classification"
    project.multilabel = False
    project.version.return_value.version = "3"
    monkeypatch.setattr(roboflow_provider, "Roboflow", sdk)
    link = "https://storage.googleapis.com/roboflow/zip?signature=private-sentinel"
    pending = Mock(status_code=202, headers={"Retry-After": "42"})
    pending.json.return_value = {"progress": 0.5}
    ready = Mock(status_code=200)
    ready.json.return_value = {"export": {"link": link}}
    export = Mock(
        side_effect=[Mock(status_code=status, text=unexpected_secret, headers={"Retry-After": "7"}), pending, ready]
    )
    monkeypatch.setattr(rfapi.http, "get", export)
    download = Mock()
    monkeypatch.setattr(roboflow_provider, "download_archive", download)
    provider = RoboflowUniverseProvider()

    resolved = provider.resolve(SOURCE, SecretStr("private"), budget)
    destination = tmp_path / "dataset.zip.part"
    provider.download(resolved, destination, budget, Mock())

    project.version.assert_called_once_with(3)
    assert export.call_count == 3
    assert any(call.args == (7.0,) for call in wait.call_args_list)
    assert any(call.args == (42.0,) for call in wait.call_args_list)
    assert export.call_args.args[0].endswith("/vision-lab/roads/3/folder?api_key=private&nocache=true")
    download.assert_called_once_with(link, destination, budget)
    assert resolved.api_key is None
    assert unexpected_secret not in str(capsys.readouterr())


@pytest.mark.parametrize("status", [429, 503])
def test_workspace_throttling_retries_with_retry_after(monkeypatch, status: int) -> None:
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    wait = Mock()
    monkeypatch.setattr(budget, "wait", wait)
    workspace = Mock()
    project = workspace.project.return_value
    project.type = "classification"
    project.multilabel = False
    project.version.return_value.version = "3"
    sdk = Mock()

    def get_workspace(name):
        rfapi.get_workspace("private", name)
        return workspace

    sdk.return_value.workspace.side_effect = get_workspace
    monkeypatch.setattr(roboflow_provider, "Roboflow", sdk)
    response = Mock(status_code=200)
    response.json.return_value = {}
    get = Mock(side_effect=[Mock(status_code=status, headers={"Retry-After": "7"}), response])
    monkeypatch.setattr(rfapi.http, "get", get)

    resolved = RoboflowUniverseProvider().resolve(SOURCE, SecretStr("private"), budget)

    assert resolved.export_format == "folder"
    assert get.call_count == 2
    assert any(call.args == (7.0,) for call in wait.call_args_list)


def test_workspace_authentication_failure_is_not_retried(monkeypatch) -> None:
    sdk = Mock()
    sdk.return_value.workspace.side_effect = lambda name: rfapi.get_workspace("private", name)
    monkeypatch.setattr(roboflow_provider, "Roboflow", sdk)
    get = Mock(return_value=Mock(status_code=401, headers={}))
    monkeypatch.setattr(rfapi.http, "get", get)
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)

    with pytest.raises(ExecutionErr, match="Could not access"):
        RoboflowUniverseProvider().resolve(SOURCE, SecretStr("private"), budget)

    assert get.call_count == 1


def test_sdk_authentication_throttle_retries(monkeypatch) -> None:
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    wait = Mock()
    monkeypatch.setattr(budget, "wait", wait)
    sdk = Mock()
    project = sdk.return_value.workspace.return_value.project.return_value
    project.type = "classification"
    project.multilabel = False
    project.version.return_value.version = "3"

    def connect(**kwargs):
        rfapi.http.post("https://api.roboflow.com/")
        return sdk.return_value

    monkeypatch.setattr(roboflow_provider, "Roboflow", connect)
    post = Mock(side_effect=[Mock(status_code=429, headers={"Retry-After": "7"}), Mock(status_code=200)])
    monkeypatch.setattr(rfapi.http, "post", post)

    assert RoboflowUniverseProvider().resolve(SOURCE, SecretStr("private"), budget).export_format == "folder"
    assert post.call_count == 2
    assert any(call.args == (7.0,) for call in wait.call_args_list)


@pytest.mark.parametrize("header", [None, "invalid"])
def test_pending_export_uses_default_poll_interval(tmp_path: Path, monkeypatch, header: str | None) -> None:
    budget = TransferBudget(ProviderStagingSettings(), lambda: None)
    wait = Mock()
    monkeypatch.setattr(budget, "wait", wait)
    pending = Mock(status_code=202, headers={"Retry-After": header} if header else {})
    pending.json.return_value = {"progress": 0.5}
    ready = Mock(status_code=200, headers={})
    ready.json.return_value = {"export": {"link": "https://app.roboflow.com/archive"}}
    monkeypatch.setattr(rfapi.http, "get", Mock(side_effect=[pending, ready]))
    monkeypatch.setattr(roboflow_provider, "download_archive", Mock())
    resolved = roboflow_provider.ResolvedDataset(SOURCE, "coco", SecretStr("private"))

    RoboflowUniverseProvider().download(resolved, tmp_path / "archive", budget, Mock())

    assert any(call.args == (2,) for call in wait.call_args_list)


def test_sdk_error_and_debug_output_are_redacted(monkeypatch, capsys, caplog) -> None:
    sentinel = "private-sentinel"

    def reject_key(**kwargs):
        sys.stdout.write(sentinel)
        sys.stderr.write(sentinel)
        logging.getLogger("urllib3.connectionpool").debug(sentinel)
        raise RuntimeError(sentinel)

    monkeypatch.setattr(roboflow_provider, "Roboflow", reject_key)
    budget = TransferBudget(ProviderStagingSettings(), Mock())
    with caplog.at_level(logging.DEBUG), pytest.raises(ExecutionErr, match="Could not access") as error:
        RoboflowUniverseProvider().resolve(SOURCE, SecretStr(sentinel), budget)

    assert sentinel not in str(error.value)
    assert sentinel not in str(capsys.readouterr())
    assert sentinel not in caplog.text
