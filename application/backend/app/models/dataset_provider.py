# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

RoboflowSlug = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$", max_length=128)]


class RoboflowUniverseSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["roboflow_universe"]
    workspace: RoboflowSlug
    project: RoboflowSlug
    version: Annotated[int, Field(strict=True, gt=0)]
