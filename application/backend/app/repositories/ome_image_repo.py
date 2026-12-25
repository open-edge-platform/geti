# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from collections.abc import Sequence
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.db.schema import MediaDB, OmeImageDB


class OmeImageSummary(NamedTuple):
    """Lightweight OME metadata fields hydrated onto ``OmeImage`` views."""

    size_z: int
    size_c: int
    size_t: int
    is_multi_file: bool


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

    def get_summary_by_media_ids(self, media_ids: Sequence[str]) -> dict[str, OmeImageSummary]:
        """Batch-fetch dimensions and storage layout for OME images without loading raw_metadata."""
        if not media_ids:
            return {}
        stmt = (
            select(
                OmeImageDB.media_id,
                OmeImageDB.size_z,
                OmeImageDB.size_c,
                OmeImageDB.size_t,
                OmeImageDB.entrypoint.is_not(None),
            )
            .join(MediaDB, MediaDB.id == OmeImageDB.media_id)
            .where(MediaDB.project_id == self.project_id, OmeImageDB.media_id.in_(media_ids))
        )
        return {
            media_id: OmeImageSummary(size_z=size_z, size_c=size_c, size_t=size_t, is_multi_file=bool(is_multi_file))
            for media_id, size_z, size_c, size_t, is_multi_file in self.db.execute(stmt).tuples()
        }

    def save(self, item: OmeImageDB) -> None:
        self.db.add(item)
        self.db.flush()
