# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import numpy as np
import pytest

from model_api.models.utils import softmax


@pytest.mark.parametrize("axis", [1, -1])
def test_softmax_normalizes_each_row(axis):
    logits = np.array([[1, 2, 3], [3, 2, 1]], dtype=np.float32)
    expected = np.stack([softmax(row) for row in logits])
    np.testing.assert_allclose(softmax(logits, axis=axis), expected, rtol=1e-6)


def test_softmax_stabilizes_each_column_independently():
    logits = np.array([[0, 1000], [0, 1000]], dtype=np.float32)
    np.testing.assert_allclose(softmax(logits, axis=0, keepdims=True), np.full((2, 2), 0.5))
