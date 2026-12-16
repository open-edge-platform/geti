# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import asyncio
import json
import os
from collections import Counter
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from getidata.categories import LabelCategories
from getidata.export_import import import_dataset
from getidata.fields import Subset
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.jobs.control_plane import JobController, JobQueue
from app.core.jobs.models import Done, ExecutionEvent, Failed, Job, JobStatus
from app.core.run import Runner, RunnerFactory
from app.db.schema import Base, DatasetItemDB, ProjectDB
from app.execution import (
    GetiTuneTrainer,
    ImportDatasetAsNewProject,
    ImportDatasetToProject,
    PrepareDataset,
    TrainingDependencies,
)
from app.execution.dataset_import.provider_download import TransferBudget
from app.execution.dataset_import.roboflow_provider import ExportFormat, ResolvedDataset, RoboflowUniverseProvider
from app.execution.dataset_import.stage_from_provider import StageDatasetFromProvider
from app.models import (
    AnnotationType,
    DatasetItem,
    DatasetItemSubset,
    FullImage,
    Label,
    Point,
    Polygon,
    Project,
    Rectangle,
    Task,
    TaskType,
)
from app.models.dataset_provider import RoboflowUniverseSource
from app.models.jobs import (
    ImportDatasetAsNewProjectJobParams,
    ImportDatasetToProjectJob,
    ImportDatasetToProjectJobParams,
    PrepareDatasetForImportJobParams,
    TrainingJobParams,
)
from app.models.jobs.stage_dataset_from_provider_job import StageDatasetFromProviderJob, StageDatasetFromProviderParams
from app.models.system import DeviceInfo
from app.services import (
    BaseWeightsService,
    DatasetRevisionService,
    DatasetService,
    LabelService,
    MediaService,
    ModelManifestService,
    ModelService,
    PipelineService,
    ProjectService,
    StagedDatasetService,
    SubsetAssigner,
    SubsetService,
    TrainingConfigurationService,
)
from app.services.media_service import ImageMetadata
from app.settings import ProviderStagingSettings

SPLITS = ("train", "valid", "test")
SUBSETS = (DatasetItemSubset.TRAINING, DatasetItemSubset.VALIDATION, DatasetItemSubset.TESTING)
TASKS: dict[ExportFormat, TaskType] = {
    "coco": TaskType.DETECTION,
    "coco-segmentation": TaskType.INSTANCE_SEGMENTATION,
    "folder": TaskType.CLASSIFICATION,
}
POLYGONS = ((1, 2, 7, 2, 7, 7), (1, 2, 1, 7, 7, 7))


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


@pytest.fixture
def import_sessions(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_engine(f"sqlite:///{tmp_path / 'geti.db'}")
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine)
    finally:
        engine.dispose()


@pytest.fixture
def import_services(tmp_path: Path) -> tuple[LabelService, MediaService, DatasetService, ProjectService]:
    labels = LabelService()
    media = MediaService(tmp_path)
    return labels, media, DatasetService(labels, media), ProjectService(tmp_path, labels, PipelineService())


def create_project(sessions: sessionmaker[Session], projects: ProjectService, task: Task) -> Project:
    with sessions.begin() as session:
        projects.set_db_session(session)
        return projects.create_project(uuid4(), "Animals", task)


def stage_and_prepare(
    staging_dir: Path, source: RoboflowUniverseSource, key: SecretStr, limits: ProviderStagingSettings
) -> UUID:
    dataset_id = uuid4()
    params = StageDatasetFromProviderParams(staged_dataset_id=dataset_id, source=source, api_key=key)
    job = StageDatasetFromProviderJob(id=uuid4(), staged_datasets_dir=staging_dir, params=params)
    job.start()
    try:
        StageDatasetFromProvider(staging_dir, limits).execute(params)
    except Exception:
        job.fail("Provider staging failed")
        raise
    job.finish()
    assert job.status == JobStatus.DONE
    PrepareDataset(staging_dir).execute(PrepareDatasetForImportJobParams(staged_dataset_id=dataset_id))
    return dataset_id


def write_export(destination: Path, export_format: ExportFormat) -> None:
    with ZipFile(destination, "w") as archive:
        for split_index, split in enumerate(SPLITS):
            images = []
            for image_id, label in enumerate(("cat", "dog", "empty"), start=1):
                if export_format == "folder" and label == "empty":
                    continue
                image = BytesIO()
                width = 16 + split_index
                Image.new("RGB", (width, 16), color=(image_id, split_index, 0)).save(image, format="PNG")
                filename = f"{label}.png"
                folder = f"{split}/{label}" if export_format == "folder" else split
                archive.writestr(f"{folder}/{filename}", image.getvalue())
                images.append({"id": image_id, "file_name": filename, "width": width, "height": 16})
            if export_format != "folder":
                annotations = [
                    {
                        "id": annotation_id,
                        "image_id": image_id,
                        "category_id": category_id,
                        "bbox": [1, 2, 6, 5],
                        "segmentation": [list(polygon)] if export_format == "coco-segmentation" else [],
                    }
                    for annotation_id, (image_id, category_id, polygon) in enumerate(
                        ((1, 7, POLYGONS[0]), (1, 7, POLYGONS[1]), (2, 8, POLYGONS[0])), start=1
                    )
                ]
                payload = {
                    "images": images,
                    "categories": [{"id": 7, "name": "cat"}, {"id": 8, "name": "dog"}],
                    "annotations": annotations,
                }
                archive.writestr(f"{split}/_annotations.coco.json", json.dumps(payload))


@pytest.fixture
def staged_roboflow_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, export_format: ExportFormat) -> UUID:
    source = RoboflowUniverseSource(provider="roboflow_universe", workspace="vision-lab", project="roads", version=3)
    monkeypatch.setattr(
        RoboflowUniverseProvider, "resolve", lambda _, source, key, budget: ResolvedDataset(source, export_format, key)
    )
    monkeypatch.setattr(
        RoboflowUniverseProvider,
        "download",
        lambda _, resolved, destination, budget, report: write_export(destination, resolved.export_format),
    )
    return stage_and_prepare(tmp_path, source, SecretStr("test-key"), ProviderStagingSettings())


@pytest.mark.parametrize("export_format", TASKS)
@pytest.mark.parametrize("new_project", [False, True], ids=["existing-project", "new-project"])
@pytest.mark.parametrize("filtered", [False, True], ids=["all-items", "filtered"])
def test_import_roboflow_export(
    tmp_path: Path,
    import_sessions: sessionmaker[Session],
    import_services: tuple[LabelService, MediaService, DatasetService, ProjectService],
    staged_roboflow_export: UUID,
    export_format: ExportFormat,
    new_project: bool,
    filtered: bool,
) -> None:
    task_type = TASKS[export_format]
    labels, media, datasets, projects = import_services
    staged = StagedDatasetService(tmp_path).find_by_id(staged_roboflow_export)
    assert staged is not None and staged.metadata is not None
    assert staged.metadata.labels == ["cat", "dog"]
    assert staged.metadata.num_images == (6 if export_format == "folder" else 9)
    assert staged.metadata.num_annotated_images == 6
    assert staged.metadata.num_annotations == (6 if export_format == "folder" else 9)
    expected_annotation_type = {
        "coco": AnnotationType.BOUNDING_BOX,
        "coco-segmentation": AnnotationType.POLYGON,
        "folder": AnnotationType.LABEL,
    }[export_format]
    assert staged.metadata.annotation_type == expected_annotation_type

    if new_project:
        ImportDatasetAsNewProject(tmp_path, projects, datasets, labels, media, import_sessions.begin).execute(
            ImportDatasetAsNewProjectJobParams(
                staged_dataset_id=staged_roboflow_export,
                project_name="Animals",
                task_type=task_type,
                labels=["cat"] if filtered else staged.metadata.labels,
                subsets=[DatasetItemSubset.VALIDATION] if filtered else None,
                include_unannotated=not filtered,
            )
        )
    else:
        task = Task(
            task_type=task_type,
            exclusive_labels=task_type == TaskType.CLASSIFICATION,
            labels=[
                Label(id=uuid4(), name="feline", color="#FF0000"),
                Label(id=uuid4(), name="canine", color="#0000FF"),
            ],
        )
        project = create_project(import_sessions, projects, task)
        ImportDatasetToProject(tmp_path, datasets, labels, media, import_sessions.begin).execute(
            ImportDatasetToProjectJobParams(
                staged_dataset_id=staged_roboflow_export,
                project_id=project.id,
                task=project.task,
                labels_mapping={"cat": "feline", "dog": None if filtered else "canine"},
                include_unannotated=not filtered,
            )
        )

    with import_sessions.begin() as session:
        projects.set_db_session(session)
        (project,) = projects.list_projects()
        assert project.task.task_type == task_type
        assert project.task.exclusive_labels == (task_type == TaskType.CLASSIFICATION)
        label_names = {label.id: label.name for label in project.task.labels}
        items = [DatasetItem.model_validate(row) for row in session.scalars(select(DatasetItemDB))]

    expected_images = {1} if filtered else {1, 2} if export_format == "folder" else {1, 2, 3}
    expected_splits = (DatasetItemSubset.VALIDATION,) if filtered and new_project else SUBSETS
    seen = Counter()
    for item in items:
        with Image.open(tmp_path / "projects" / str(project.id) / "dataset" / f"{item.id}.png") as image:
            image_id, split_index, _ = image.crop((0, 0, 1, 1)).tobytes()
        assert item.subset == SUBSETS[split_index]
        seen[item.subset, image_id] += 1
        assert item.user_reviewed == (image_id != 3)
        annotations = item.annotation_data or []
        if image_id == 3:
            assert annotations == []
            continue
        label_name = ("cat", "dog")[image_id - 1] if new_project else ("feline", "canine")[image_id - 1]
        assert all([label_names[label.id] for label in ann.labels] == [label_name] for ann in annotations)
        shapes = [ann.shape for ann in annotations]
        if export_format == "coco":
            assert shapes == [Rectangle(x=1, y=2, width=6, height=5)] * (2 if image_id == 1 else 1)
        elif export_format == "coco-segmentation":
            assert shapes == [
                Polygon(points=[Point(x=x, y=y) for x, y in zip(polygon[::2], polygon[1::2], strict=True)])
                for polygon in (POLYGONS if image_id == 1 else POLYGONS[:1])
            ]
        else:
            assert shapes == [FullImage()]
    assert seen == Counter((subset, image_id) for subset in expected_splits for image_id in expected_images)


@pytest.mark.parametrize("export_format", ["folder"])
@pytest.mark.parametrize("new_project", [False, True], ids=["existing-project", "new-project"])
def test_import_roboflow_classification_into_incompatible_task(
    tmp_path: Path,
    import_sessions: sessionmaker[Session],
    import_services: tuple[LabelService, MediaService, DatasetService, ProjectService],
    staged_roboflow_export: UUID,
    new_project: bool,
) -> None:
    labels, media, datasets, projects = import_services
    task = Task(
        task_type=TaskType.DETECTION,
        labels=[Label(id=uuid4(), name=label, color="#FF0000") for label in ("cat", "dog")],
    )
    project = create_project(import_sessions, projects, task)

    with pytest.raises(ValueError, match="YoloClsSample conversion to DetectionImportExportSample is not supported"):
        if new_project:
            ImportDatasetAsNewProject(tmp_path, projects, datasets, labels, media, import_sessions.begin).execute(
                ImportDatasetAsNewProjectJobParams(
                    staged_dataset_id=staged_roboflow_export,
                    project_name="Incompatible project",
                    task_type=task.task_type,
                    labels=[label.name for label in task.labels],
                    subsets=None,
                )
            )
        else:
            ImportDatasetToProject(tmp_path, datasets, labels, media, import_sessions.begin).execute(
                ImportDatasetToProjectJobParams(
                    staged_dataset_id=staged_roboflow_export, project_id=project.id, task=project.task
                )
            )

    with import_sessions.begin() as session:
        assert session.scalars(select(ProjectDB.id)).all() == [str(project.id)]
        assert session.scalars(select(DatasetItemDB)).first() is None
    assert not (tmp_path / "projects" / str(project.id) / "dataset").exists()


@pytest.mark.parametrize("export_format", ["coco"])
@pytest.mark.asyncio
async def test_import_roboflow_failure_does_not_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    import_sessions: sessionmaker[Session],
    import_services: tuple[LabelService, MediaService, DatasetService, ProjectService],
    staged_roboflow_export: UUID,
) -> None:
    labels, media, datasets, projects = import_services
    task = Task(task_type=TaskType.DETECTION, labels=[Label(id=uuid4(), name="cat", color="#FF0000")])
    project = create_project(import_sessions, projects, task)
    create_image = media.create_image

    def fail_second_image(metadata: ImageMetadata):
        if create_attempt.call_count == 2:
            raise OSError("Simulated media write failure")
        return create_image(metadata)

    create_attempt = Mock(side_effect=fail_second_image)
    monkeypatch.setattr(media, "create_image", create_attempt)
    importer = ImportDatasetToProject(tmp_path, datasets, labels, media, import_sessions.begin)
    job = ImportDatasetToProjectJob(
        id=uuid4(),
        project_id=project.id,
        params=ImportDatasetToProjectJobParams(
            staged_dataset_id=staged_roboflow_export,
            project_id=project.id,
            task=project.task,
            labels_mapping={"dog": None},
        ),
    )

    def import_events() -> Iterator[ExecutionEvent]:
        try:
            importer.execute(job.params)
        except Exception as exc:
            yield Failed(str(exc))
        else:
            yield Done()

    runner = Mock(spec=Runner)
    runner.events.side_effect = import_events
    factory = Mock(spec=RunnerFactory)
    factory.for_job.return_value = runner
    queue = JobQueue()
    completed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def signal_completion(_job: Job) -> None:
        loop.call_soon_threadsafe(completed.set)

    controller = JobController(queue, factory, max_parallel_jobs=1, completion_hooks={job.job_type: signal_completion})
    await queue.submit(job)
    await controller.start()
    try:
        await asyncio.wait_for(completed.wait(), timeout=10)
    finally:
        await controller.stop()

    factory.for_job.assert_called_once_with(job)
    runner.start.assert_called_once()
    assert job.status == JobStatus.FAILED
    assert job.error == "Simulated media write failure"
    assert queue.list_all() == [job]
    assert create_attempt.call_count == 2
    with import_sessions.begin() as session:
        assert session.scalars(select(DatasetItemDB)).first() is None


@pytest.mark.parametrize(
    ("export_format", "architecture_id"),
    [
        ("coco", "object-detection-atss-mobilenet-v2"),
        ("coco-segmentation", "instance-segmentation-mask-rcnn-resnet50"),
        ("folder", "image-classification-mobilenet-v3-large"),
    ],
    ids=["detection", "segmentation", "classification"],
)
def test_live_roboflow_import_and_train(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    import_sessions: sessionmaker[Session],
    import_services: tuple[LabelService, MediaService, DatasetService, ProjectService],
    export_format: ExportFormat,
    architecture_id: str,
) -> None:
    """Set ROBOFLOW_LIVE_<TASK>_VERSION to workspace/project/version and supply ROBOFLOW_API_KEY.

    Tasks are DETECTION, INSTANCE_SEGMENTATION and CLASSIFICATION. Use small, trainable versions
    with annotated images in all three splits and at least two classes for classification.
    """
    task_type = TASKS[export_format]
    var = f"ROBOFLOW_LIVE_{task_type.name}_VERSION"
    if not (target := os.getenv(var)):
        pytest.skip(f"Set {var} to opt into the live staging, import and training check")
    key = SecretStr(os.environ["ROBOFLOW_API_KEY"])
    workspace, project_slug, version = target.split("/")
    source = RoboflowUniverseSource(
        provider="roboflow_universe", workspace=workspace, project=project_slug, version=int(version)
    )
    resolve = RoboflowUniverseProvider.resolve

    def resolve_expected_format(
        provider: RoboflowUniverseProvider,
        source: RoboflowUniverseSource,
        credentials: SecretStr,
        budget: TransferBudget,
    ) -> ResolvedDataset:
        resolved = resolve(provider, source, credentials, budget)
        assert resolved.export_format == export_format, f"{var} must point to a {task_type.value} dataset"
        return resolved

    monkeypatch.setattr(RoboflowUniverseProvider, "resolve", resolve_expected_format)
    dataset_id = stage_and_prepare(
        tmp_path,
        source,
        key,
        ProviderStagingSettings(deadline=120, max_archive_bytes=32 * 1024**2, max_extracted_bytes=64 * 1024**2),
    )
    staged = import_dataset(tmp_path / str(dataset_id) / "dataset")
    assert isinstance(staged.label_categories, LabelCategories)

    labels, media, datasets, projects = import_services
    ImportDatasetAsNewProject(tmp_path, projects, datasets, labels, media, import_sessions.begin).execute(
        ImportDatasetAsNewProjectJobParams(
            staged_dataset_id=dataset_id,
            project_name="Roboflow smoke test",
            task_type=task_type,
            labels=list(staged.label_categories.labels),
            subsets=None,
            include_unannotated=False,
        )
    )
    manifest = ModelManifestService.get_model_manifest_by_id(model_manifest_id=architecture_id)
    configuration = TrainingConfigurationService()
    with import_sessions.begin() as session:
        projects.set_db_session(session)
        (project,) = projects.list_projects()
        assert set(session.scalars(select(DatasetItemDB.subset).where(DatasetItemDB.user_reviewed))) == set(SUBSETS)
        configuration.set_db_session(session)
        config = configuration.get_by_model_architecture(project.id, manifest.id)
        config.algo_level_parameters.training.max_epochs = 1
        config.algo_level_parameters.training.num_workers = 0
        configuration.update(project.id, manifest.id, config)

    trainer = GetiTuneTrainer(
        TrainingDependencies(
            data_dir=tmp_path,
            base_weights_service=BaseWeightsService(tmp_path),
            subset_service=SubsetService(),
            dataset_service=datasets,
            dataset_revision_service=DatasetRevisionService(tmp_path),
            model_service=ModelService(tmp_path),
            training_configuration_service=configuration,
            subset_assigner=SubsetAssigner(),
            db_session_factory=import_sessions.begin,
        )
    )
    params = TrainingJobParams(
        job_id=uuid4(),
        project_id=project.id,
        task=project.task,
        device=DeviceInfo.cpu(),
        model_architecture_id=manifest.id,
        model_architecture_name=manifest.name,
    )
    weights = trainer.prepare_weights(training_params=params)
    training_config, getitune_config = trainer.prepare_training_configuration(training_params=params, task=project.task)
    dataset_info = trainer.prepare_training_dataset(
        project_id=project.id,
        task=project.task,
        training_config=training_config,
        getitune_training_config=getitune_config,
    )
    checkpoint, _ = trainer.train_model(
        training_config=getitune_config,
        dataset_info=dataset_info,
        weights_path=weights,
        model_id=params.model_id,
        device=params.device,
        has_model_revision=params.has_model_revision,
    )
    assert checkpoint.exists()
