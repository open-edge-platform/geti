# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
Upload a getidata dataset to a Hugging Face Hub dataset repository.

Hugging Face is an upload *destination*, not a disk format: it does not fit
the DataFormat registry used for load/save on the local filesystem. Instead,
this module provides an upload sink that materializes one of the existing
export formats with the regular exporters and transfers the resulting file
tree to a Hub dataset repository with huggingface_hub. The format choice
stays with the caller: the repository contains exactly the tree the
corresponding zip archive contains, plus a generated README.md dataset card.

For the native getidata layout (DataFormat.GETIDATA or None) that tree is the
only layout that round-trips losslessly back into Geti:

- data.parquet: the dataset DataFrame (portable, relative media paths)
- metadata.json: schema, categories and video metadata
- images/ (and videos/): the exported media files
- README.md: a generated dataset card describing the layout

huggingface_hub is an optional dependency: it is imported lazily and a
helpful ImportError is raised when it is missing, mirroring the pattern of
model_api.utils.hf_hub_helper. Install it with the huggingface extra:
pip install 'getidata[huggingface]'.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from .data_formats.base import DataFormat
from .export_import import VERSION, ExportMode, export_dataset

if TYPE_CHECKING:
    from .dataset import Dataset, DType

_HF_IMPORT_ERROR = (
    "Uploading datasets to the Hugging Face Hub requires the 'huggingface_hub' package. "
    "Install it with: pip install 'getidata[huggingface]'"
)

# Repository IDs are 'namespace/name'. The identifier rules mirror
# huggingface_hub's own validation (huggingface_hub.utils._validators.
# validate_repo_id, huggingface_hub 1.x): ASCII letters, digits, '_', '-' and
# '.'; 1-96 characters per part; parts can neither start nor end with '-' or
# '.'; '--' and '..' are forbidden; a trailing '.git' is forbidden. The rules
# are replicated here rather than imported because the check must run before
# the lazy huggingface_hub import, so an invalid id fails before any Hub call.
# The separator is required: there is deliberately no bare-name resolution
# against the token owner's namespace, so the target repository is always the
# exact one the caller asked for.
_REPO_ID_PATTERN = re.compile(
    r"""
    \b[\w\-.]{1,96}\b/ # namespace: a personal account or organization
    \b # the repository name starts at a word boundary
    [\w\-.]{1,96} # repository name
    \b # the repository name ends at a word boundary
    """,
    re.VERBOSE | re.ASCII,
)

DEFAULT_ENDPOINT = "https://huggingface.co"

# Markdown helpers for the generated dataset card: a single backtick and a
# fenced code block. Built via chr(96) so the source stays plain ASCII quotes.
_BT = chr(96)
_FENCE = _BT * 3


def validate_hf_repo_id(repo_id: str) -> None:
    """
    Validate a Hugging Face repository ID.

    Args:
        repo_id: Repository ID in 'namespace/name' form.

    Raises:
        ValueError: If the repository ID is not a valid Hub identifier.
    """
    if not isinstance(repo_id, str) or _REPO_ID_PATTERN.fullmatch(repo_id) is None:
        raise ValueError(
            f"Invalid Hugging Face repository ID: {repo_id!r}. "
            "Expected 'namespace/name' with 1-96 characters per part, using letters, digits, '_', '-' and '.' "
            "(parts cannot start or end with '-' or '.')."
        )
    if "--" in repo_id or ".." in repo_id:
        raise ValueError(f"Invalid Hugging Face repository ID: {repo_id!r}. Cannot contain '--' or '..'.")
    if repo_id.endswith(".git"):
        raise ValueError(f"Invalid Hugging Face repository ID: {repo_id!r}. Cannot end with '.git'.")


def _subset_split_counts(dataset: Dataset[DType]) -> list[dict[str, Any]]:
    """Count the samples per subset, for the dataset card's 'splits' section."""
    from .fields.datasets import SubsetField

    splits: list[dict[str, Any]] = []
    for attr_name, attr_info in dataset.schema.attributes.items():
        if not isinstance(attr_info.field, SubsetField) or attr_name not in dataset.df.columns:
            continue
        value_counts = dataset.df[attr_name].value_counts()
        for row in value_counts.sort(attr_name).iter_rows(named=True):
            splits.append({"name": str(row[attr_name]), "num_examples": int(row["count"])})
    return splits


def _label_names(dataset: Dataset[DType]) -> list[str]:
    """Collect the label names of all attributes that carry label categories."""
    from .categories import LabelCategories

    labels: list[str] = []
    for attr_name in dataset.schema.attributes:
        categories = dataset.schema.get_categories_for_field(attr_name)
        if isinstance(categories, LabelCategories):
            labels.extend(label for label in categories.labels if label not in labels)
    return labels


class _CardFormat:
    """Per-format sections of the generated dataset card."""

    def __init__(self, name: str, layout: list[str], usage: list[str], reimport: str) -> None:
        self.name = name
        self.layout = layout
        self.usage = usage
        self.reimport = reimport


_CARD_FORMATS: dict[DataFormat, _CardFormat] = {
    DataFormat.GETIDATA: _CardFormat(
        name="the native getidata layout",
        layout=[
            "- 'data.parquet' - the dataset table; media paths are relative to the repository root",
            "- 'metadata.json' - schema and category (label) definitions",
            "- 'images/', 'videos/' - the media files referenced by the table",
        ],
        usage=[
            "Load the table with any Parquet reader (e.g. polars, pyarrow) or the 'load_dataset' builder:",
            "",
            _FENCE + "python",
            "import polars as pl",
            "df = pl.read_parquet(" + '"hf://datasets/{repo_id}/data.parquet")',
            _FENCE,
        ],
        reimport=(
            "Download the repository (e.g. 'huggingface_hub.snapshot_download(..., repo_type=\"dataset\")') "
            "and import the folder with 'getidata.import_dataset' or the Geti application's "
            "dataset import dialog."
        ),
    ),
    DataFormat.COCO: _CardFormat(
        name="the COCO format",
        layout=[
            "- 'annotations.json' - images, categories and annotations in COCO JSON form",
            "- 'images/' - the exported media files referenced by the annotations",
        ],
        usage=[
            "Load the dataset with any COCO toolchain (e.g. 'pycocotools'):",
            "",
            _FENCE + "python",
            "from pycocotools.coco import COCO",
            "coco = COCO('annotations.json')",
            _FENCE,
        ],
        reimport=(
            "Download the repository and import the folder with 'getidata.import_dataset' "
            "(auto-detected as COCO) or the Geti application's dataset import dialog."
        ),
    ),
    DataFormat.VOC: _CardFormat(
        name="the Pascal VOC format",
        layout=[
            "- 'JPEGImages/' - the exported media files",
            "- 'Annotations/' - one XML annotation file per image",
        ],
        usage=["Load the dataset with any Pascal VOC tooling (e.g. Datumaro, torchvision 'VOCDetection')."],
        reimport=(
            "Download the repository and import the folder with 'getidata.import_dataset' "
            "(auto-detected as VOC) or the Geti application's dataset import dialog."
        ),
    ),
    DataFormat.YOLO: _CardFormat(
        name="the traditional YOLO format",
        layout=[
            "- 'obj_train_data/', 'obj_valid_data/', 'obj_test_data/' - images and '.txt' label files per subset",
            "- 'obj.names' - the class names",
            "- 'obj.data' - the dataset configuration",
        ],
        usage=["Load the dataset with any YOLO training stack that accepts the traditional layout."],
        reimport=(
            "Download the repository and import the folder with 'getidata.import_dataset' "
            "(auto-detected as YOLO) or the Geti application's dataset import dialog."
        ),
    ),
    DataFormat.YOLO_ULTRALYTICS: _CardFormat(
        name="the Ultralytics YOLO format",
        layout=[
            "- 'images/', 'labels/' - the media and '.txt' label files, one subdirectory per subset",
            "- 'data.yaml' - the dataset configuration with the class names",
        ],
        usage=[
            "Train or evaluate with the Ultralytics toolchain:",
            "",
            _FENCE + "python",
            "from ultralytics import YOLO",
            "model = YOLO('yolo11n.pt')",
            "model.train(data='data.yaml')",
            _FENCE,
        ],
        reimport=(
            "Download the repository and import the folder with 'getidata.import_dataset' "
            "(auto-detected as YOLO) or the Geti application's dataset import dialog."
        ),
    ),
    DataFormat.YOLO_ULTRALYTICS_CLS: _CardFormat(
        name="the Ultralytics YOLO classification format",
        layout=[
            "- 'train/', 'val/', 'test/' - one subdirectory per class, holding that class' images",
        ],
        usage=[
            "Train or evaluate with the Ultralytics toolchain:",
            "",
            _FENCE + "python",
            "from ultralytics import YOLO",
            "model = YOLO('yolo11n-cls.pt')",
            "model.train(data='.')",
            _FENCE,
        ],
        reimport=(
            "Download the repository and import the folder with 'getidata.import_dataset' "
            "(auto-detected as YOLO classification) or the Geti application's dataset import dialog."
        ),
    ),
    DataFormat.YOLO_ULTRALYTICS_SEG: _CardFormat(
        name="the Ultralytics YOLO segmentation format",
        layout=[
            "- 'images/', 'labels/' - the media and polygon '.txt' label files, one subdirectory per subset",
            "- 'data.yaml' - the dataset configuration with the class names",
        ],
        usage=[
            "Train or evaluate with the Ultralytics toolchain:",
            "",
            _FENCE + "python",
            "from ultralytics import YOLO",
            "model = YOLO('yolo11n-seg.pt')",
            "model.train(data='data.yaml')",
            _FENCE,
        ],
        reimport=(
            "Download the repository and import the folder with 'getidata.import_dataset' "
            "(auto-detected as YOLO segmentation) or the Geti application's dataset import dialog."
        ),
    ),
}


def generate_dataset_card(
    dataset: Dataset[DType],
    repo_id: str,
    export_format: DataFormat | None = None,
    *,
    license: str | None = None,
) -> str:
    """
    Generate a Hugging Face dataset card (README.md) for a getidata dataset.

    The card carries YAML front matter with the split sizes and tags that the
    Hub can use for indexing, followed by a body documenting the repository
    layout of the chosen export format, the label names, the feature schema,
    and how to load the data or re-import it into Geti. Split names keep
    Geti's terms ('TRAINING' / 'VALIDATION' / 'TESTING').

    Args:
        dataset: The dataset that will be uploaded.
        repo_id: The destination Hub repository ID.
        export_format: The export format whose file tree is uploaded; None
            means the native getidata layout.
        license: Optional license identifier (e.g. 'apache-2.0') for the
            front matter. When omitted, no 'license' key is written and the
            card consumer must decide.

    Returns:
        The full README.md content, ready to be written to the repository.
    """
    if export_format is None:
        export_format = DataFormat.GETIDATA
    card_format = _CARD_FORMATS[export_format]

    front_matter: dict[str, Any] = {
        "tags": ["geti"],
        "dataset_info": {
            "splits": _subset_split_counts(dataset),
            "num_examples": len(dataset),
        },
    }
    if license is not None:
        front_matter["license"] = license

    labels = _label_names(dataset)
    features = sorted(dataset.schema.attributes.keys())

    lines = [
        "---",
        yaml.safe_dump(front_matter, sort_keys=True).rstrip("\n"),
        "---",
        "",
        f"# {repo_id}",
        "",
        "This dataset was exported from [Intel Geti](https://docs.geti.intel.com) in "
        f"{card_format.name} (getidata {VERSION}).",
        "",
        "## Repository layout",
        "",
        *card_format.layout,
        "",
        "## Usage",
        "",
        *(line.replace("{repo_id}", repo_id) for line in card_format.usage),
        "",
    ]
    if labels:
        lines += [
            "## Labels",
            "",
            ", ".join(f"{_BT}{label}{_BT}" for label in labels),
            "",
        ]
    if features:
        lines += [
            "## Features",
            "",
            ", ".join(f"{_BT}{name}{_BT}" for name in features),
            "",
        ]
    lines += [
        "## Re-import into Geti",
        "",
        card_format.reimport,
        "",
    ]
    return "\n".join(lines)


def upload_dataset_to_huggingface(  # noqa: PLR0913 - destination options map 1:1 to Hub call parameters
    dataset: Dataset[DType],
    export_format: DataFormat | None,
    repo_id: str,
    *,
    token: str,
    endpoint: str | None = None,
    private: bool = True,
    create_repo: bool = True,
    revision: str = "main",
    license: str | None = None,
) -> str:
    """
    Export *dataset* in the chosen format and upload it to a Hugging Face Hub dataset repository.

    The dataset is first materialized in *export_format*'s standard file tree
    (see getidata.export_import.export_dataset - the same tree the
    corresponding zip archive contains; None means the native getidata
    layout) to a temporary directory, together with a generated README.md
    dataset card, and then uploaded with HfApi.upload_folder. No archive is
    ever created on this path.

    Args:
        dataset: The dataset to upload.
        export_format: The export format whose file tree is uploaded, e.g.
            DataFormat.COCO; None or DataFormat.GETIDATA select the native
            getidata layout.
        repo_id: Destination repository ID in 'namespace/name' form. Validated
            against the Hub's identifier rules before any Hub call.
        token: Hugging Face access token, supplied by the caller. The sink
            never reads credentials from the server environment.
        endpoint: Hugging Face Hub endpoint; defaults to the public Hub
            ('https://huggingface.co'). Point this at a Hub-compatible
            enterprise endpoint when needed.
        private: Whether to create the repository as private. Ignored when
            the repository already exists or *create_repo* is False.
        create_repo: Whether to create the repository when it does not exist.
            When False, the upload fails if the repository is missing.
        revision: The branch/revision to upload to.
        license: Optional license identifier written to the dataset card.

    Returns:
        The URL of the uploaded dataset repository.

    Raises:
        ImportError: If huggingface_hub is not installed.
        ValueError: If *repo_id* is not a valid Hub repository ID.
    """
    try:
        from huggingface_hub import HfApi
    except ImportError as error:
        raise ImportError(_HF_IMPORT_ERROR) from error

    validate_hf_repo_id(repo_id)

    with tempfile.TemporaryDirectory() as temp_dir:
        # export_dataset requires the output directory to not exist yet
        export_dir = Path(temp_dir) / "dataset"
        export_dataset(
            dataset=dataset,
            data_format=export_format,
            output_path=export_dir,
            export_media=ExportMode.COPY,
        )
        card_path = export_dir / "README.md"
        card_path.write_text(generate_dataset_card(dataset, repo_id, export_format, license=license), encoding="utf-8")

        api = HfApi(token=token, endpoint=endpoint)
        if create_repo:
            api.create_repo(repo_id=repo_id, repo_type="dataset", private=private, exist_ok=True)
        # delete_patterns makes the repository an exact mirror of this export:
        # upload_folder alone only adds and updates files, so a re-export with
        # fewer samples would leave the removed media behind. Files a user
        # added to the repository by hand are also removed - the repository is
        # treated as export-owned.
        api.upload_folder(
            repo_id=repo_id,
            repo_type="dataset",
            folder_path=export_dir,
            revision=revision,
            delete_patterns=["**"],
        )

    return f"{api.endpoint.rstrip('/')}/datasets/{repo_id}"
