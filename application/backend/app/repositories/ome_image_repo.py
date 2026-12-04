# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.db.schema import MediaDB, OmeImageDB


class OmeImageRepository:
    """Persist structural OME metadata scoped to a project's media."""

    def __init__(self, project_id: str, db: Session) -> None:
        self.project_id = project_id
        self.db = db

    def get_by_id(self, media_id: str, *, include_raw_metadata: bool = False) -> OmeImageDB | None:
        stmt = (
            select(OmeImageDB)
            .join(MediaDB, MediaDB.id == OmeImageDB.media_id)
            .where(MediaDB.project_id == self.project_id, OmeImageDB.media_id == media_id)
        )
        if not include_raw_metadata:
            stmt = stmt.options(defer(OmeImageDB.raw_metadata))
        return self.db.scalar(stmt)

    def get_dimensions_by_media_ids(self, media_ids: Sequence[str]) -> dict[str, tuple[int, int, int]]:
        """Batch-fetch (size_z, size_c, size_t) for OME images without loading raw_metadata."""
        if not media_ids:
            return {}
        stmt = (
            select(OmeImageDB.media_id, OmeImageDB.size_z, OmeImageDB.size_c, OmeImageDB.size_t)
            .join(MediaDB, MediaDB.id == OmeImageDB.media_id)
            .where(MediaDB.project_id == self.project_id, OmeImageDB.media_id.in_(media_ids))
        )
        return {
            media_id: (size_z, size_c, size_t) for media_id, size_z, size_c, size_t in self.db.execute(stmt).tuples()
        }

    def save(self, item: OmeImageDB) -> None:
        self.db.add(item)
        self.db.flush()
