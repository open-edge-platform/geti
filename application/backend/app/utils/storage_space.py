# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import shutil
from pathlib import Path


def has_storage_space(path: Path, size: int) -> bool:
    """Check whether the filesystem containing path has enough free space."""
    return size <= shutil.disk_usage(path).free
