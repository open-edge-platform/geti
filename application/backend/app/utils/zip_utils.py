# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import PurePosixPath, PureWindowsPath


def is_unsafe_zip_path(name: str, path: PurePosixPath) -> bool:
    """Check the same ZIP member path on POSIX and Windows."""
    return (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or bool(PureWindowsPath(name).drive)
        or any(":" in part or part.endswith((".", " ")) for part in path.parts)
    )
