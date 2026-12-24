# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import shutil
from contextlib import suppress
from pathlib import Path
from uuid import UUID

from loguru import logger

STAGED_ARCHIVE_FILENAME = "dataset.zip"
PROVIDER_WORK_DIR = ".provider-staging"


def provider_work_dir(staging_dir: Path, staged_dataset_id: UUID) -> Path:
    """Return a job workspace outside the visible UUID staging directories."""
    return staging_dir / PROVIDER_WORK_DIR / str(staged_dataset_id)


def publish_provider_archive(staging_dir: Path, staged_dataset_id: UUID) -> None:
    """Atomically expose a validated archive under its reserved ID."""
    archive_dir = provider_work_dir(staging_dir, staged_dataset_id)
    destination = staging_dir / str(staged_dataset_id)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    if not (archive_dir / STAGED_ARCHIVE_FILENAME).is_file():
        raise FileNotFoundError(archive_dir / STAGED_ARCHIVE_FILENAME)
    archive_dir.rename(destination)


def clean_provider_staging(staging_dir: Path, staged_dataset_id: UUID) -> None:
    """Reconcile staging after a worker exits, including forced termination."""
    work_dir = provider_work_dir(staging_dir, staged_dataset_id)
    try:
        with suppress(FileNotFoundError):
            shutil.rmtree(work_dir)
    except OSError:
        logger.error("Could not clean provider staging files for dataset {}", staged_dataset_id)
