# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

from sqlalchemy import MetaData, create_engine, text

from app.db.import_export.import_project import _import_table


def test_import_table_maps_legacy_video_id_to_parent_id(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    columns_info = {"id": {"type": "TEXT"}, "parent_id": {"type": "TEXT"}}

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE media (id TEXT PRIMARY KEY, parent_id TEXT)"))
        count = _import_table(
            conn,
            MetaData(),
            "media",
            [{"id": "media-1", "video_id": None}],
            columns_info,
        )
        rows = conn.execute(text("SELECT id, parent_id FROM media")).fetchall()

    assert count == 1
    assert rows == [("media-1", None)]
