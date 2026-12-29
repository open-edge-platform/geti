# Copyright (C) 2022-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

import pytest

from getidata.format_detection import find_dataset_root


@pytest.mark.parametrize("extra", ["README.txt", "other_directory/"])
def test_find_dataset_root_preserves_ambiguous_layout(tmp_path: Path, extra: str):
    (tmp_path / "dataset").mkdir()
    if extra.endswith("/"):
        (tmp_path / extra).mkdir()
    else:
        (tmp_path / extra).touch()

    assert find_dataset_root(tmp_path) == tmp_path


def test_find_dataset_root_with_only_metadata(tmp_path: Path):
    (tmp_path / "__MACOSX").mkdir()
    (tmp_path / ".DS_Store").touch()

    assert find_dataset_root(tmp_path) == tmp_path
