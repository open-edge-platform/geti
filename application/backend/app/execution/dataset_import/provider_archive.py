# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import json
import stat
import unicodedata
import zlib
from hashlib import sha256
from io import BufferedReader
from math import isfinite
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from getidata.data_formats.base import IMAGE_EXTENSIONS
from getidata.data_formats.coco.io import ROBOFLOW_SUBSETS
from getidata.data_formats.yolo.constants import UNANNOTATED_DIR_NAME
from pathvalidate import is_valid_filename

from app.execution.base import ExecutionErr
from app.utils.storage_space import has_storage_space
from app.utils.zip_utils import is_unsafe_zip_path

from .provider_download import TransferBudget
from .roboflow_provider import ExportFormat

_COCO_ANNOTATIONS = "_annotations.coco.json"
_README_FILES = {"README.dataset.txt", "README.roboflow.txt"}
_FOLDER_SPLITS = {"train", "valid", "val", "test"}


class _ZipDirectoryReader(BufferedReader):
    # ZipFile reads the central directory in one request during construction.
    directory_limit: int | None = None

    def read(self, size: int | None = -1, /) -> bytes:
        limit = self.directory_limit
        if limit is None:
            return super().read(size)
        if size is not None and size > limit:
            raise ExecutionErr("Roboflow ZIP central directory exceeds the size limit")
        data = super().read(limit + 1 if size is None or size < 0 else size)
        if len(data) > limit:
            raise ExecutionErr("Roboflow ZIP central directory exceeds the size limit")
        return data


def _archive_path(name: object) -> PurePosixPath:
    if not isinstance(name, str):
        raise ExecutionErr("Roboflow archive contains an invalid file path")
    parts = name.removesuffix("/").split("/")
    path = PurePosixPath(name)
    if is_unsafe_zip_path(name, path) or any(
        part in ("", ".") or not is_valid_filename(part, platform="universal") for part in parts
    ):
        raise ExecutionErr("Roboflow archive contains an unsafe file path")
    return path


def _read_members(zipped: ZipFile, budget: TransferBudget) -> tuple[dict[PurePosixPath, ZipInfo], int]:
    limits = budget.limits
    members = zipped.infolist()
    if not members or len(members) > limits.max_members:
        raise ExecutionErr("Roboflow archive has an invalid number of entries")
    files: dict[PurePosixPath, ZipInfo] = {}
    paths: dict[str, PurePosixPath] = {}
    explicit_paths: set[PurePosixPath] = set()
    directories: set[PurePosixPath] = set()
    total_bytes = 0
    for member in members:
        budget.remaining()
        path = _archive_path(member.orig_filename)
        kind = stat.S_IFMT(member.external_attr >> 16)
        directory = member.is_dir()
        if (
            kind not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
            or member.external_attr & 0x400  # Windows reparse point
            or member.flag_bits & 1  # encrypted
            or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            or (directory and member.file_size)
        ):
            raise ExecutionErr("Roboflow archive contains an unsupported ZIP entry")
        if path in explicit_paths or (not directory and path in directories):
            raise ExecutionErr("Roboflow archive contains duplicate or conflicting paths")
        explicit_paths.add(path)
        if directory:
            directories.add(path)
        else:
            files[path] = member
        for component in (path, *path.parents):
            key = unicodedata.normalize("NFC", component.as_posix()).casefold()
            if paths.setdefault(key, component) != component or (component != path and component in files):
                raise ExecutionErr("Roboflow archive contains duplicate or conflicting paths")
        directories.update(path.parents)
        total_bytes += member.file_size
        if total_bytes > limits.max_extracted_bytes:
            raise ExecutionErr("Roboflow archive exceeds the extracted size limit")
        if member.file_size > max(1, member.compress_size) * limits.max_compression_ratio:
            raise ExecutionErr("Roboflow archive exceeds the compression ratio limit")
    return files, total_bytes


def _check_geometry(annotation: dict, *, segmentation: bool) -> None:
    shape = annotation.get("segmentation", [])
    if annotation.get("iscrowd", 0) or annotation.get("keypoints"):
        raise ExecutionErr("Roboflow archive contains unsupported COCO annotation geometry")
    if segmentation:
        if (
            not isinstance(shape, list)
            or len(shape) != 1
            or not isinstance(shape[0], list)
            or len(shape[0]) < 6
            or len(shape[0]) % 2
            or not all(type(value) in (int, float) and isfinite(value) for value in shape[0])
        ):
            raise ExecutionErr("Roboflow instance segmentation requires one polygon per instance")
    elif shape != []:
        raise ExecutionErr("Roboflow detection archives must contain bounding boxes")
    bbox = annotation["bbox"]
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or not all(type(value) in (int, float) and isfinite(value) for value in bbox)
        or min(bbox[2:]) <= 0
    ):
        raise ExecutionErr("Roboflow archive contains an invalid COCO bounding box")


def _coco_categories(categories: list[dict], budget: TransferBudget) -> dict[int, str]:
    names: dict[int, str] = {}
    for category in categories:
        budget.remaining()
        category_id, name = category["id"], category["name"]
        if type(category_id) is not int or not isinstance(name, str) or not name.strip() or category_id in names:
            raise ExecutionErr("Roboflow archive contains invalid COCO labels")
        names[category_id] = name
    return names


def _check_coco_annotations(
    data: dict,
    split: str,
    expected: set[PurePosixPath],
    categories: dict[int, str],
    budget: TransferBudget,
    *,
    segmentation: bool,
) -> None:
    images: set[int] = set()
    referenced: set[PurePosixPath] = set()
    for image in data["images"]:
        budget.remaining()
        image_id = image["id"]
        path = PurePosixPath(split) / _archive_path(image["file_name"])
        if type(image_id) is not int or image_id in images or path not in expected or path in referenced:
            raise ExecutionErr("Roboflow archive contains invalid COCO image references")
        images.add(image_id)
        referenced.add(path)
    if referenced != expected:
        raise ExecutionErr("Roboflow archive contains images missing from its COCO index")

    annotations: set[int] = set()
    instance_boxes: set[tuple[int, int, tuple[float, ...]]] = set()
    for annotation in data["annotations"]:
        budget.remaining()
        annotation_id = annotation["id"]
        if (
            type(annotation_id) is not int
            or annotation_id in annotations
            or annotation["image_id"] not in images
            or annotation["category_id"] not in categories
        ):
            raise ExecutionErr("Roboflow archive contains invalid COCO annotation references")
        annotations.add(annotation_id)
        _check_geometry(annotation, segmentation=segmentation)
        if segmentation:
            # Getidata currently deduplicates instances by label and box rounded to two decimals.
            box = (annotation["image_id"], annotation["category_id"], tuple(round(v, 2) for v in annotation["bbox"]))
            if box in instance_boxes:
                raise ExecutionErr("Roboflow segmentation archive contains instances the COCO loader would merge")
            instance_boxes.add(box)


def _verify_member(zipped: ZipFile, member: ZipInfo, budget: TransferBudget, *, hash_image: bool) -> bytes | None:
    digest = sha256() if hash_image else None
    with zipped.open(member) as stream:
        while chunk := stream.read(1024**2):
            budget.remaining()
            if digest is not None:
                digest.update(chunk)
    return digest.digest() if digest is not None else None


def _verify_coco_files(
    zipped: ZipFile,
    images: dict[str, set[PurePosixPath]],
    annotations: dict[str, ZipInfo],
    budget: TransferBudget,
    *,
    segmentation: bool,
) -> None:
    if not images.keys() <= annotations.keys():
        raise ExecutionErr("Roboflow COCO archive is missing an annotation file")
    categories: dict[int, str] | None = None
    for split, member in annotations.items():
        budget.remaining()
        data = json.loads(zipped.read(member))
        if not all(isinstance(data[section], list) for section in ("categories", "images", "annotations")):
            raise ExecutionErr("Roboflow archive contains an invalid COCO index")
        split_categories = _coco_categories(data["categories"], budget)
        if categories is None:
            categories = split_categories
        elif categories != split_categories:
            raise ExecutionErr("Roboflow archive contains inconsistent COCO categories across splits")
        _check_coco_annotations(
            data,
            split,
            images.get(split, set()),
            categories,
            budget,
            segmentation=segmentation,
        )


def _verify_files(
    zipped: ZipFile, files: dict[PurePosixPath, ZipInfo], export_format: ExportFormat, budget: TransferBudget
) -> None:
    classification = export_format == "folder"
    splits = _FOLDER_SPLITS if classification else ROBOFLOW_SUBSETS
    images: dict[str, set[PurePosixPath]] = {}
    annotations: dict[str, ZipInfo] = {}
    image_labels: dict[bytes, str] = {}
    depth = 3 if classification else 2
    for path, member in files.items():
        budget.remaining()
        split = path.parts[0]
        if not classification and split in splits and path.parts == (split, _COCO_ANNOTATIONS):
            if member.file_size > budget.limits.max_annotation_bytes:
                raise ExecutionErr("Roboflow annotation file exceeds the size limit")
            annotations[split] = member
            continue  # Reading the JSON below verifies its CRC.
        is_image = split in splits and len(path.parts) == depth and path.suffix.lower() in IMAGE_EXTENSIONS
        if is_image:
            if classification and path.parent.name.lower() == UNANNOTATED_DIR_NAME:
                raise ExecutionErr("Roboflow classification archive uses a reserved class name")
            images.setdefault(split, set()).add(path)
        elif path.as_posix() not in _README_FILES:
            raise ExecutionErr("Roboflow archive layout does not match the requested dataset format")
        digest = _verify_member(zipped, member, budget, hash_image=classification and is_image)
        label = path.parent.name
        if digest is not None and image_labels.setdefault(digest, label) != label:
            raise ExecutionErr("Roboflow classification archive assigns one image to multiple classes")

    if not images or (classification and "valid" in images and "val" in images):
        raise ExecutionErr("Roboflow archive has a missing or ambiguous image split")
    if not classification:
        _verify_coco_files(zipped, images, annotations, budget, segmentation=export_format == "coco-segmentation")


def validate_provider_archive(archive: Path, export_format: ExportFormat, budget: TransferBudget) -> None:
    """Validate ZIP integrity, resource limits and the selected format before publication."""
    try:
        with archive.open("rb", buffering=0) as raw, _ZipDirectoryReader(raw) as stream:
            stream.directory_limit = budget.limits.max_central_directory_bytes
            with ZipFile(stream) as zipped:
                stream.directory_limit = None
                files, expanded_bytes = _read_members(zipped, budget)
                if not has_storage_space(archive.parent, expanded_bytes):
                    raise ExecutionErr("Insufficient storage space to prepare the Roboflow archive")
                _verify_files(zipped, files, export_format, budget)
    except (BadZipFile, zlib.error, EOFError, KeyError, TypeError, ValueError, OverflowError):
        raise ExecutionErr("Roboflow returned an invalid or damaged dataset ZIP") from None
