# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import os
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

import pytest
from getidata.categories import LabelCategories
from getidata.data_formats.base import IMAGE_EXTENSIONS
from getidata.data_formats.yolo.sample import YoloClsSample
from getidata.export_import import import_dataset
from getidata.fields import Subset
from requests import PreparedRequest, Response, Session
from requests.exceptions import RequestException
from roboflow import Roboflow
from roboflow.adapters.rfapi import RoboflowError, get_version_export


@pytest.mark.parametrize("export_format", ["coco", "coco-segmentation", "folder"])
def test_version_export_contract(monkeypatch: pytest.MonkeyPatch, export_format: str) -> None:
    project = {
        "id": "example/pets",
        "name": "Pets",
        "annotation": "animals",
        "type": "classification",
        "classes": {},
        "colors": {},
        "created": 0,
        "updated": 0,
        "images": 1,
        "unannotated": 0,
        "public": True,
        "splits": {},
    }
    versions = [
        {
            "id": f"example/pets/{number}",
            "augmentation": {},
            "created": 0,
            "images": 1,
            "preprocessing": {},
            "splits": {},
        }
        for number in (9, 2)
    ]
    export_path = f"/example/pets/2/{export_format}"
    link = "https://cdn.example.invalid/archive.zip"
    exchanges = iter(
        [
            ("POST", "/", 200, {"workspace": "other"}),
            ("GET", "/example", 200, {"workspace": {"name": "Example", "url": "example", "projects": []}}),
            ("GET", "/example/pets", 200, {"project": project}),
            ("GET", "/example/pets", 200, {"versions": versions}),
            ("GET", export_path, 202, {"progress": "0.25"}),
            ("GET", export_path, 200, {"export": {"link": link}}),
        ]
    )

    def send(_session: Session, request: PreparedRequest, **_kwargs: object) -> Response:
        method, path, status, payload = next(exchanges)
        assert request.method == method
        assert urlsplit(str(request.url)).path == path
        response = Response()
        response.status_code = status
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(Session, "send", send)
    key = "dummy-key"
    version = Roboflow(api_key=key).workspace("example").project("pets").version(2)
    assert version.id == "example/pets/2"
    args = (key, version.workspace, version.project, version.version, export_format)
    assert get_version_export(*args) == {"ready": False, "progress": 0.25}
    assert get_version_export(*args) == {"export": {"link": link}}


def _download_fixture(url: str, hosts: set[str], archive: Path) -> list[str]:
    visited = []
    with Session() as session:
        session.trust_env = False
        for _ in range(6):
            parsed = urlsplit(url)
            hostname = parsed.hostname
            if not hostname or parsed.scheme != "https" or hostname not in hosts or parsed.username or parsed.password:
                pytest.fail(f"Unapproved export host: {parsed.hostname}", pytrace=False)
            visited.append(hostname)
            with session.get(url, stream=True, timeout=15, allow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                with archive.open("wb") as output:
                    for chunk in response.iter_content(65536):
                        if output.tell() + len(chunk) > 32 * 1024 * 1024:
                            pytest.fail("Select a live fixture under 32 MiB", pytrace=False)
                        output.write(chunk)
                break
        else:
            pytest.fail("Too many archive redirects", pytrace=False)
    return visited


def test_live_folder_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_property) -> None:
    """Set ROBOFLOW_LIVE_VERSION=workspace/project/number and ROBOFLOW_API_KEY for a tiny classification dataset.

    ROBOFLOW_LIVE_HOSTS lists comma-separated HTTPS hosts approved for this check.
    An unfamiliar hostname is reported before connecting. Use a fixture with all three splits.
    """
    target = os.getenv("ROBOFLOW_LIVE_VERSION")
    if not target:
        pytest.skip("Set ROBOFLOW_LIVE_VERSION to opt into the live folder export check")
    workspace, project, number = target.split("/")
    hosts = set(os.environ["ROBOFLOW_LIVE_HOSTS"].lower().split(","))
    key = os.environ["ROBOFLOW_API_KEY"]
    deadline = time.monotonic() + 60
    send = Session.send

    def send_before_deadline(session: Session, request: PreparedRequest, **kwargs) -> Response:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            pytest.fail("Roboflow SDK deadline expired", pytrace=False)
        kwargs["timeout"] = min(15, remaining)
        return send(session, request, **kwargs)

    try:
        with monkeypatch.context() as sdk:
            sdk.setattr(Session, "send", send_before_deadline)
            version = Roboflow(api_key=key).workspace(workspace).project(project).version(int(number))
            for _ in range(30):
                export = get_version_export(key, workspace, project, version.version, "folder")
                if export.get("ready") is not False:
                    break
                time.sleep(1)
            else:
                pytest.fail("Folder export remained pending", pytrace=False)
        ready = export.get("export")
        if not isinstance(ready, dict) or not isinstance(ready.get("link"), str):
            pytest.fail("Folder export returned no archive link", pytrace=False)
        url = ready["link"]
        archive = tmp_path / "folder.zip"
        visited = _download_fixture(url, hosts, archive)
    except (RequestException, RuntimeError, RoboflowError, KeyError, ValueError):
        pytest.fail("Roboflow live lookup or archive transfer failed", pytrace=False)

    record_property("folder_export_hosts", ",".join(visited))
    _assert_folder_archive(archive, tmp_path / "extracted")


def _assert_folder_archive(archive: Path, extract_dir: Path) -> None:
    splits = {"train": Subset.TRAINING, "valid": Subset.VALIDATION, "val": Subset.VALIDATION, "test": Subset.TESTING}
    with ZipFile(archive) as zipped:
        if sum(member.file_size for member in zipped.infolist()) > 64 * 1024 * 1024:
            pytest.fail("Select a smaller classification fixture")
        expected_images = set()
        for member in zipped.infolist():
            image = PurePosixPath(member.filename)
            if (
                not member.is_dir()
                and len(image.parts) >= 3
                and image.parts[-3] in splits
                and image.suffix.lower() in IMAGE_EXTENSIONS
            ):
                expected_images.add(image.as_posix())

    dataset = import_dataset(archive, extract_dir=extract_dir)
    assert dataset.dtype is YoloClsSample
    categories = dataset.schema.attributes["label"].categories
    assert isinstance(categories, LabelCategories)
    assert {sample.subset for sample in dataset} == set(splits.values())
    actual_images = []
    for sample in dataset:
        image = Path(sample.image)
        actual_images.append(image.relative_to(extract_dir).as_posix())
        assert splits[image.parent.parent.name] == sample.subset
        assert sample.label is not None
        assert categories.labels[sample.label] == image.parent.name
    assert sorted(actual_images) == sorted(expected_images)
