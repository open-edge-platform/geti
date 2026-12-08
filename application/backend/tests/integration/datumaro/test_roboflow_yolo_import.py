# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import pytest
from getidata.categories import LabelCategories
from getidata.export_import import import_dataset
from getidata.fields import Subset
from PIL import Image
from pydantic import SecretStr

from app.core.jobs.models import JobStatus
from app.execution import PrepareDataset
from app.execution.dataset_import.roboflow_provider import ExportFormat, ResolvedDataset, RoboflowUniverseProvider
from app.execution.dataset_import.stage_from_provider import StageDatasetFromProvider
from app.models.dataset_provider import RoboflowUniverseSource
from app.models.jobs import PrepareDatasetForImportJobParams
from app.models.jobs.stage_dataset_from_provider_job import StageDatasetFromProviderJob, StageDatasetFromProviderParams
from app.settings import ProviderStagingSettings


def test_prepare_roboflow_yolo_archive(tmp_path: Path) -> None:
    dataset_id = uuid4()
    staged_dir = tmp_path / str(dataset_id)
    staged_dir.mkdir()
    archive_path = staged_dir / "roboflow.zip"
    image = BytesIO()
    Image.new("RGB", (100, 100)).save(image, format="JPEG")

    with ZipFile(archive_path, "w") as archive:
        archive.writestr(
            "data.yaml",
            "train: ../train/images\nval: ../valid/images\ntest: ../test/images\nnc: 1\nnames: ['License_Plate']\n",
        )
        for split in ("train", "valid", "test"):
            archive.writestr(f"{split}/images/{split}.jpg", image.getvalue())
            archive.writestr(f"{split}/labels/{split}.txt", "0 0.5 0.5 0.4 0.2\n")

    PrepareDataset(staged_datasets_dir=tmp_path).execute(PrepareDatasetForImportJobParams(staged_dataset_id=dataset_id))

    dataset = import_dataset(staged_dir / "dataset")
    assert isinstance(dataset.label_categories, LabelCategories)
    assert list(dataset.label_categories.labels) == ["License_Plate"]
    assert len(dataset) == 3
    assert {Path(sample.image.path).stem: sample.subset for sample in dataset} == {
        "train": Subset.TRAINING,
        "valid": Subset.VALIDATION,
        "test": Subset.TESTING,
    }
    for sample in dataset:
        assert sample.labels.tolist() == [0]
        assert sample.bboxes.tolist() == [[50, 50, 40, 20]]


@pytest.mark.parametrize("export_format", ["coco", "coco-segmentation", "folder"])
def test_stage_and_prepare_roboflow_export(tmp_path: Path, monkeypatch, export_format: ExportFormat) -> None:
    """Carry the Phase 1 splits, repeated filenames and unannotated samples into Geti format."""
    dataset_id = uuid4()
    source = RoboflowUniverseSource(provider="roboflow_universe", workspace="vision-lab", project="roads", version=3)
    params = StageDatasetFromProviderParams(staged_dataset_id=dataset_id, source=source, api_key=SecretStr("test-key"))
    job = StageDatasetFromProviderJob(id=uuid4(), staged_datasets_dir=tmp_path, params=params)
    record = {
        "id": 1,
        "image_id": 1,
        "category_id": 7,
        "bbox": [1, 2, 3, 4],
        "segmentation": [[1, 2, 4, 3, 2, 6]] if export_format == "coco-segmentation" else [],
    }

    def download(resolved, destination, budget, report):
        with ZipFile(destination, "w") as archive:
            for split in ("train", "valid", "test"):
                image = BytesIO()
                Image.new("RGB", (16, 16)).save(image, format="PNG")
                if resolved.export_format == "folder":
                    archive.writestr(f"{split}/cat/frame.png", image.getvalue())
                    continue
                filenames = ("frame.png", "empty.png")
                for filename in filenames:
                    archive.writestr(f"{split}/{filename}", image.getvalue())
                payload = {
                    "images": [
                        {"id": image_id, "file_name": filename, "width": 16, "height": 16}
                        for image_id, filename in enumerate(filenames, 1)
                    ],
                    "categories": [{"id": 7, "name": "cat"}],
                    "annotations": [record],
                }
                archive.writestr(f"{split}/_annotations.coco.json", json.dumps(payload))

    monkeypatch.setattr(
        RoboflowUniverseProvider, "resolve", lambda _, source, key, budget: ResolvedDataset(source, export_format, key)
    )
    monkeypatch.setattr(RoboflowUniverseProvider, "download", staticmethod(download))

    job.start()
    StageDatasetFromProvider(tmp_path, ProviderStagingSettings()).execute(params)
    job.finish()
    assert job.status == JobStatus.DONE
    PrepareDataset(tmp_path).execute(PrepareDatasetForImportJobParams(staged_dataset_id=dataset_id))

    dataset = import_dataset(tmp_path / str(dataset_id) / "dataset")
    assert isinstance(dataset.label_categories, LabelCategories)
    assert tuple(dataset.label_categories.labels) == ("cat",)
    assert {sample.subset for sample in dataset} == {Subset.TRAINING, Subset.VALIDATION, Subset.TESTING}
    if export_format == "folder":
        assert len(dataset) == 3
        assert all(sample.label == 0 for sample in dataset)
    else:
        assert len(dataset) == 6
        annotated = [sample for sample in dataset if sample.labels is not None and len(sample.labels)]
        assert len(annotated) == 3
        for sample in annotated:
            assert sample.labels.tolist() == [0]
            if export_format == "coco-segmentation":
                assert [polygon.tolist() for polygon in sample.polygons] == [[[1, 2], [4, 3], [2, 6]]]
            else:
                assert sample.bboxes.tolist() == [record["bbox"]]
