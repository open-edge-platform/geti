# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import numpy as np
from numpy.typing import NDArray

from app.models import Region


def sample_coordinates(
    crop: Region, output_size: tuple[int, int] | None, output_region: Region | None = None
) -> tuple[NDArray[np.intp], NDArray[np.intp]] | None:
    """Build an optional downsampling grid in level-local coordinates.

    Args:
        crop: Source region in level-local pixel coordinates.
        output_size: Optional downsampled ``(width, height)`` target dimensions.
        output_region: Optional slice within the downsampled grid preserving global sampling coordinates.

    Returns:
        A tuple of ``(x_indices, y_indices)`` arrays in level-local coordinates, or ``None`` if not downsampling.

    Raises:
        ValueError: If ``output_region`` is passed without ``output_size``, or dimensions are out of bounds.
    """
    if output_size is None:
        if output_region is not None:
            raise ValueError("OME output_region requires output_size.")
        return None
    width, height = output_size
    if not 0 < width <= crop.width or not 0 < height <= crop.height:
        raise ValueError("OME output size must be positive and no larger than the selected region.")
    coordinates = (
        np.linspace(crop.x, crop.x + crop.width - 1, width, dtype=np.intp),
        np.linspace(crop.y, crop.y + crop.height - 1, height, dtype=np.intp),
    )
    if output_region is None:
        return coordinates
    if output_region.x + output_region.width > width or output_region.y + output_region.height > height:
        raise ValueError("OME output region extends beyond the sampled output.")
    return (
        coordinates[0][output_region.x : output_region.x + output_region.width],
        coordinates[1][output_region.y : output_region.y + output_region.height],
    )
