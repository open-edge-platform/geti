# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from typing import ClassVar
from unittest.mock import patch

import pytest
from pydantic import SecretStr

from app.core.jobs.models import JobParams


def test_confidential_params_require_secret_cleanup():
    with pytest.raises(TypeError, match=r"must implement clear_secrets\(\)"):

        class MissingSecretCleanup(JobParams):
            confidential: ClassVar[bool] = True
            api_key: SecretStr | None


class TestJob:
    def test_timestamps_are_set_when_the_job_is_created(self, fxt_job):
        with patch("app.core.jobs.models.job.datetime") as mock_datetime:
            mock_datetime.now.return_value.timestamp.return_value = 123.0
            job = fxt_job()

        assert job.submitted_at == 123.0
        assert job.updated_at == 123.0
