# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Unit tests for the Hugging Face Hub dataset upload sink.

All Hub interactions are mocked: tests inject a fake huggingface_hub
module into sys.modules so that no network access or real token is ever
required (mirroring the pattern used by model_api for its Hub helpers).
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import polars as pl
import pytest
import yaml
from PIL import Image

from getidata.categories import LabelCategories, MaskCategories
from getidata.data_formats.base import DataFormat
from getidata.data_formats.voc.sample import VocSample
from getidata.data_formats.yolo.sample import YoloSample, YoloSegSample
from getidata.dataset import Dataset, Sample
from getidata.export_import import DATAFRAME_FILE, METADATA_FILE, VERSION
from getidata.fields import ImageInfo, Subset, image_field, image_path_field, label_field, subset_field
from getidata.huggingface import generate_dataset_card, upload_dataset_to_huggingface, validate_hf_repo_id
from getidata.media import LazyImage


class ClsSample(Sample):
    image: np.ndarray = image_field(dtype=pl.UInt8(), format="RGB")
    label: int = label_field()
    subset: Subset = subset_field()


class PathSample(Sample):
    image: str = image_path_field()
    label: int = label_field()
    subset: Subset = subset_field()


def _make_cls_dataset() -> Dataset:
    dataset = Dataset(ClsSample, categories={"label": LabelCategories(labels=("cat", "dog"))})
    dataset.append(ClsSample(image=np.zeros((4, 4, 3), dtype=np.uint8), label=0, subset=Subset.TRAINING))
    dataset.append(ClsSample(image=np.zeros((4, 4, 3), dtype=np.uint8), label=1, subset=Subset.VALIDATION))
    return dataset


def _make_path_dataset(image_path: Path) -> Dataset:
    dataset = Dataset(PathSample, categories={"label": LabelCategories(labels=("cat",))})
    dataset.append(PathSample(image=str(image_path), label=0, subset=Subset.TRAINING))
    return dataset


def _make_detection_dataset(image_path: Path) -> Dataset:
    dataset = Dataset(YoloSample, categories={"labels": LabelCategories(labels=("cat", "dog"))})
    dataset.append(
        YoloSample(
            image=LazyImage(str(image_path)),
            image_info=ImageInfo(height=2, width=2),
            bboxes=np.array([[1.0, 1.0, 1.0, 1.0]], dtype=np.float32),
            labels=np.array([0], dtype=np.int32),
            subset=Subset.TRAINING,
        )
    )
    return dataset


def _make_voc_dataset(image_path: Path) -> Dataset:
    colormap = MaskCategories.generate(size=2, include_background=True).colormap
    dataset = Dataset(
        VocSample,
        categories={
            "labels": LabelCategories(labels=("cat", "dog")),
            "class_mask": MaskCategories(labels=["cat", "dog"], colormap=colormap),
        },
    )
    dataset.append(
        VocSample(
            image=LazyImage(str(image_path)),
            image_info=ImageInfo(height=2, width=2),
            bboxes=np.array([[0, 0, 2, 2]], dtype=np.float32),
            labels=np.array([0], dtype=np.uint32),
            difficult=np.array([False]),
            truncated=np.array([False]),
            occluded=np.array([False]),
            pose=np.array(["Frontal"], dtype=object),
            class_mask=None,
            instance_mask=None,
            subset=Subset.TRAINING,
        )
    )
    return dataset


def _make_seg_dataset(image_path: Path) -> Dataset:
    dataset = Dataset(YoloSegSample, categories={"labels": LabelCategories(labels=("cat", "dog"))})
    polygons = np.empty(1, dtype=object)
    polygons[0] = np.asarray([[0, 0], [2, 0], [2, 2]], dtype=np.float32)
    dataset.append(
        YoloSegSample(
            image=LazyImage(str(image_path)),
            image_info=ImageInfo(height=2, width=2),
            polygons=polygons,
            labels=np.array([0], dtype=np.int32),
            subset=Subset.TRAINING,
        )
    )
    return dataset


class TestValidateRepoId:
    @pytest.mark.parametrize(
        "repo_id",
        [
            "user/my-dataset",
            "org_1/model.v2",
            "a/b",
            "A-B.c/d_e.f",
            "123/456",  # digits are allowed in both parts
            "_user/_name",  # like the Hub, '_' is a word character and may lead or trail a part
            "a" * 96 + "/b",  # the Hub's per-part length limit is 96 characters
            "a/" + "b" * 96,
        ],
    )
    def test_accepts_valid_repo_ids(self, repo_id: str):
        validate_hf_repo_id(repo_id)

    @pytest.mark.parametrize(
        "repo_id",
        [
            "",
            "my-dataset",  # bare names are rejected: no resolution against the token owner's namespace
            "/leading-slash",
            "trailing-slash/",
            "-starts-with-dash",
            "has space",
            "a//b",
            "a/b/c",
            "acme/my--dataset",  # '--' is forbidden, as on the Hub
            "us--er/name",  # '--' is forbidden in the namespace too, as on the Hub
            "acme/my..dataset",  # '..' is forbidden, as on the Hub
            "acme/my-dataset-",  # parts cannot end with '-'
            "acme/my-dataset.",  # parts cannot end with '.'
            "acme/-my-dataset",  # parts cannot start with '-'
            "acme/.my-dataset",  # parts cannot start with '.'
            "acme-/name",
            ".acme/name",
            "acme/my-dataset\n",  # fullmatch, not match: a trailing newline is not part of the id
            "acme/my-dataset.git",  # a trailing '.git' is forbidden, as on the Hub
            "a" * 97 + "/b",  # per-part length limit is 96
            "a/" + "b" * 97,
            "user/caf" + chr(233),  # the allowed charset is ASCII-only, as on the Hub
        ],
    )
    def test_rejects_invalid_repo_ids(self, repo_id: str):
        with pytest.raises(ValueError, match="Invalid Hugging Face repository ID"):
            validate_hf_repo_id(repo_id)


class TestGenerateDatasetCard:
    def test_card_contains_front_matter_labels_and_splits(self):
        card = generate_dataset_card(_make_cls_dataset(), "user/my-dataset", license="apache-2.0")

        assert card.startswith("---\n")
        front_matter = yaml.safe_load(card.split("---")[1])
        assert front_matter["license"] == "apache-2.0"
        assert front_matter["tags"] == ["geti"]
        assert front_matter["dataset_info"]["num_examples"] == 2
        assert {split["name"]: split["num_examples"] for split in front_matter["dataset_info"]["splits"]} == {
            "TRAINING": 1,
            "VALIDATION": 1,
        }

        assert "# user/my-dataset" in card
        bt = chr(96)
        assert f"{bt}cat{bt}, {bt}dog{bt}" in card
        assert "data.parquet" in card
        assert "metadata.json" in card
        assert VERSION in card

    def test_card_omits_license_when_not_provided(self):
        card = generate_dataset_card(_make_cls_dataset(), "user/my-dataset", None)
        front_matter = yaml.safe_load(card.split("---")[1])
        assert "license" not in front_matter

    @pytest.mark.parametrize(
        ("export_format", "expected_layout"),
        [
            (None, "data.parquet"),
            (DataFormat.GETIDATA, "metadata.json"),
            (DataFormat.COCO, "annotations.json"),
            (DataFormat.VOC, "JPEGImages"),
            (DataFormat.YOLO, "obj.names"),
            (DataFormat.YOLO_ULTRALYTICS, "data.yaml"),
            (DataFormat.YOLO_ULTRALYTICS_CLS, "train/"),
            (DataFormat.YOLO_ULTRALYTICS_SEG, "data.yaml"),
        ],
    )
    def test_card_documents_the_chosen_formats_layout(self, export_format: DataFormat | None, expected_layout: str):
        card = generate_dataset_card(_make_cls_dataset(), "user/my-dataset", export_format)
        assert expected_layout in card
        # The front matter is recorded from the dataset for every format
        front_matter = yaml.safe_load(card.split("---")[1])
        assert front_matter["dataset_info"]["num_examples"] == 2


class TestUploadDatasetToHuggingface:
    def test_raises_helpful_error_when_huggingface_hub_is_missing(self):
        with (
            patch.dict(sys.modules, {"huggingface_hub": None}),
            pytest.raises(ImportError, match=r"getidata\[huggingface\]"),
        ):
            upload_dataset_to_huggingface(_make_cls_dataset(), None, "user/my-dataset", token="dummy-token")

    def test_requires_a_token(self):
        with pytest.raises(TypeError, match="token"):
            upload_dataset_to_huggingface(  # pyrefly: ignore[missing-argument]
                _make_cls_dataset(), None, "user/my-dataset"
            )

    def test_raises_on_invalid_repo_id_before_any_hub_call(self):
        fake_hub = MagicMock()
        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            with pytest.raises(ValueError, match="Invalid Hugging Face repository ID"):
                upload_dataset_to_huggingface(_make_cls_dataset(), None, "not a repo id", token="dummy-token")
            fake_hub.HfApi.assert_not_called()

    def test_raises_on_bare_repo_name_before_any_hub_call(self):
        fake_hub = MagicMock()
        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            with pytest.raises(ValueError, match="Invalid Hugging Face repository ID"):
                upload_dataset_to_huggingface(_make_cls_dataset(), None, "my-dataset", token="dummy-token")
            fake_hub.HfApi.assert_not_called()

    def test_exports_native_layout_creates_repo_and_uploads_folder(self):
        dataset = _make_cls_dataset()
        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://huggingface.co"
        uploaded_files: list[str] = []
        uploaded_card: list[str] = []

        def _record_upload(**kwargs):
            folder = Path(str(kwargs["folder_path"]))
            uploaded_files.extend(sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()))
            uploaded_card.append((folder / "README.md").read_text(encoding="utf-8"))

        api_instance.upload_folder.side_effect = _record_upload

        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            url = upload_dataset_to_huggingface(
                dataset,
                None,
                "user/my-dataset",
                token="dummy-token",
                private=False,
                license="mit",
            )

        assert url == "https://huggingface.co/datasets/user/my-dataset"
        fake_hub.HfApi.assert_called_once_with(token="dummy-token", endpoint=None)
        api_instance.create_repo.assert_called_once_with(
            repo_id="user/my-dataset", repo_type="dataset", private=False, exist_ok=True
        )
        upload_kwargs = api_instance.upload_folder.call_args.kwargs
        assert upload_kwargs["repo_id"] == "user/my-dataset"
        assert upload_kwargs["repo_type"] == "dataset"
        assert upload_kwargs["revision"] == "main"
        assert upload_kwargs["delete_patterns"] == ["**"]

        # The uploaded folder is the native getidata layout plus the dataset card
        assert DATAFRAME_FILE in uploaded_files
        assert METADATA_FILE in uploaded_files
        assert "README.md" in uploaded_files
        assert "license: mit" in uploaded_card[0]

    @pytest.mark.parametrize(
        ("export_format", "dataset_kind", "signature_files", "media_prefix"),
        [
            (None, "yolo", [DATAFRAME_FILE, METADATA_FILE], "images/"),
            (DataFormat.GETIDATA, "yolo", [DATAFRAME_FILE, METADATA_FILE], "images/"),
            (DataFormat.COCO, "yolo", ["annotations.json"], "images/"),
            (DataFormat.VOC, "voc", ["Annotations/"], "JPEGImages/"),
            (DataFormat.YOLO, "yolo", ["obj.names"], "obj_train_data/"),
            (DataFormat.YOLO_ULTRALYTICS, "yolo", ["data.yaml"], "images/"),
            (DataFormat.YOLO_ULTRALYTICS_SEG, "seg", ["data.yaml"], "images/"),
        ],
    )
    def test_uploads_the_chosen_formats_file_tree_plus_card(
        self,
        tmp_path: Path,
        export_format: DataFormat | None,
        dataset_kind: str,
        signature_files: list[str],
        media_prefix: str,
    ):
        """The uploaded folder is the chosen format's standard tree (with its media) plus the generated card."""
        image_path = tmp_path / "img0.png"
        Image.fromarray(np.zeros((2, 2, 3), dtype=np.uint8)).save(image_path)
        dataset_factory = {
            "yolo": _make_detection_dataset,
            "voc": _make_voc_dataset,
            "seg": _make_seg_dataset,
        }[dataset_kind]
        dataset = dataset_factory(image_path)

        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://huggingface.co"
        uploaded_files: list[str] = []
        uploaded_card: list[str] = []

        def _record_upload(**kwargs):
            folder = Path(str(kwargs["folder_path"]))
            uploaded_files.extend(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
            uploaded_card.append((folder / "README.md").read_text(encoding="utf-8"))

        api_instance.upload_folder.side_effect = _record_upload

        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            url = upload_dataset_to_huggingface(dataset, export_format, "user/tree-test", token="dummy-token")

        assert url == "https://huggingface.co/datasets/user/tree-test"
        assert "README.md" in uploaded_files
        for prefix in signature_files:
            assert any(name.startswith(prefix) for name in uploaded_files)
        # Media files are part of every tree, in the format's own media folder
        assert any(name.startswith(media_prefix) for name in uploaded_files)
        # The card documents the chosen format
        assert "geti" in uploaded_card[0]

    def test_uploads_classification_tree_for_yolo_cls(self, tmp_path: Path):
        image_path = tmp_path / "img0.png"
        Image.fromarray(np.zeros((2, 2, 3), dtype=np.uint8)).save(image_path)
        dataset = Dataset(PathSample, categories={"label": LabelCategories(labels=("cat",))})
        dataset.append(PathSample(image=str(image_path), label=0, subset=Subset.TRAINING))

        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://huggingface.co"
        uploaded_files: list[str] = []

        def _record_upload(**kwargs):
            folder = Path(str(kwargs["folder_path"]))
            uploaded_files.extend(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

        api_instance.upload_folder.side_effect = _record_upload

        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            upload_dataset_to_huggingface(
                dataset, DataFormat.YOLO_ULTRALYTICS_CLS, "user/cls-test", token="dummy-token"
            )

        # One class subdirectory inside the train split, holding the image
        assert any(name.startswith("train/") and name.endswith(".png") for name in uploaded_files)
        assert "README.md" in uploaded_files

    def test_skips_repo_creation_when_create_repo_is_false(self):
        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://hub.example.com"
        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            url = upload_dataset_to_huggingface(
                _make_cls_dataset(), None, "user/my-dataset", token="dummy-token", create_repo=False
            )

        api_instance.create_repo.assert_not_called()
        api_instance.upload_folder.assert_called_once()
        assert url == "https://hub.example.com/datasets/user/my-dataset"

    def test_re_running_an_export_is_safe(self):
        """Re-exporting to the same repository is idempotent and overwrites.

        Backs the design document's re-run guarantee: create_repo is
        called with exist_ok=True on every run, and each run uploads the
        freshly exported folder over the previous repository contents.
        """
        dataset = _make_cls_dataset()
        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://huggingface.co"

        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            first_url = upload_dataset_to_huggingface(dataset, None, "user/my-dataset", token="dummy-token")
            second_url = upload_dataset_to_huggingface(dataset, None, "user/my-dataset", token="dummy-token")

        assert first_url == second_url == "https://huggingface.co/datasets/user/my-dataset"
        # Creation is idempotent: every run tolerates the existing repository.
        assert api_instance.create_repo.call_count == 2
        for call in api_instance.create_repo.call_args_list:
            assert call.kwargs["repo_id"] == "user/my-dataset"
            assert call.kwargs["exist_ok"] is True
        # The second run re-uploads as an exact mirror: delete_patterns removes
        # repository files that are absent from the new export.
        assert api_instance.upload_folder.call_count == 2
        for call in api_instance.upload_folder.call_args_list:
            assert call.kwargs["repo_id"] == "user/my-dataset"
            assert call.kwargs["delete_patterns"] == ["**"]

    def test_custom_endpoint_is_forwarded(self):
        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://hf.onprem.example.com"
        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            upload_dataset_to_huggingface(
                _make_cls_dataset(),
                None,
                "team/ds",
                token="dummy-token",
                endpoint="https://hf.onprem.example.com",
            )

        fake_hub.HfApi.assert_called_once_with(token="dummy-token", endpoint="https://hf.onprem.example.com")

    def test_upload_includes_exported_media_files(self, tmp_path: Path):
        image_path = tmp_path / "img0.png"
        Image.fromarray(np.zeros((2, 2, 3), dtype=np.uint8)).save(image_path)
        dataset = _make_path_dataset(image_path)

        fake_hub = MagicMock()
        api_instance = fake_hub.HfApi.return_value
        api_instance.endpoint = "https://huggingface.co"
        uploaded_files: list[str] = []

        def _record_upload(**kwargs):
            folder = Path(str(kwargs["folder_path"]))
            uploaded_files.extend(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())

        api_instance.upload_folder.side_effect = _record_upload

        with patch.dict(sys.modules, {"huggingface_hub": fake_hub}):
            upload_dataset_to_huggingface(dataset, None, "user/with-media", token="dummy-token")

        assert any(name.startswith("images/") for name in uploaded_files)
