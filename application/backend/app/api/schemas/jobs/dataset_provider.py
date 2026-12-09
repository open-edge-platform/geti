# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.models.dataset_provider import RoboflowUniverseSource


class RoboflowCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: Annotated[SecretStr, Field(min_length=1)]

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, key: SecretStr) -> SecretStr:
        if not key.get_secret_value().strip():
            raise ValueError("API key must not be blank")
        return key


class StageDatasetFromProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: RoboflowUniverseSource
    credentials: RoboflowCredentials


class StageDatasetFromProviderMetadata(BaseModel):
    staged_dataset_id: UUID
    source: RoboflowUniverseSource
    bytes_received: int | None = None
    bytes_total: int | None = None
