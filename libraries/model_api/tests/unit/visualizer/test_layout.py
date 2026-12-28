"""Test layout."""

# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import numpy as np
from PIL import Image

from model_api.visualizer import Flatten, HStack, Scene
from model_api.visualizer.layout.layout import Layout
from model_api.visualizer.primitive import Overlay


def test_flatten_layout(mock_image: Image, mock_scene: Scene):
    """Test if the layout is created correctly."""
    overlay = np.zeros((100, 100, 3), dtype=np.uint8)
    overlay[50, 50] = [255, 0, 0]
    overlay = Image.fromarray(overlay)

    expected_image = Image.blend(mock_image, overlay, 0.4)
    mock_scene.layout = Flatten(Overlay)
    assert mock_scene.render() == expected_image


def test_flatten_layout_with_no_primitives(mock_image: Image, mock_scene: Scene):
    """Test if the layout is created correctly."""
    mock_scene.layout = Flatten()
    assert mock_scene.render() == mock_image


def test_hstack_layout():
    """Test if the layout is created correctly."""
    blue_overlay = np.zeros((100, 100, 3), dtype=np.uint8)
    blue_overlay[50, 50] = [0, 0, 255]
    blue_overlay = Image.fromarray(blue_overlay)

    red_overlay = np.zeros((100, 100, 3), dtype=np.uint8)
    red_overlay[50, 50] = [255, 0, 0]
    red_overlay = Image.fromarray(red_overlay)

    mock_scene = Scene(
        base=Image.new("RGB", (100, 100)),
        overlay=[Overlay(blue_overlay, opacity=1.0), Overlay(red_overlay, opacity=1.0)],
        layout=HStack(Overlay),
    )

    expected_image = Image.new("RGB", (200, 100))
    expected_image.paste(blue_overlay, (0, 0))
    expected_image.paste(red_overlay, (100, 0))

    assert mock_scene.render() == expected_image


def test_layout_abstract_compute_on_primitive():
    """Test that Layout._compute_on_primitive is abstract and can be implemented."""

    class TestLayout(Layout):
        def _compute_on_primitive(self, primitive, image, scene):
            # Call super to cover the abstract pass body
            return Layout._compute_on_primitive(self, primitive, image, scene)  # noqa: SLF001

        def __call__(self, scene):
            return scene.base

    layout = TestLayout()
    img = Image.new("RGB", (50, 50))
    scene = Scene(base=img, layout=layout)
    assert scene.render() == img
    # Explicitly call _compute_on_primitive to cover the abstract body
    assert layout._compute_on_primitive(Overlay, img, scene) is None  # noqa: SLF001
