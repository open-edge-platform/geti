// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { OmeImageMetadata } from '@/api/types';

// Keep renders well inside the backend's 384 MiB working-memory budget while avoiding unnecessary resampling
// when a native pyramid level is already close to the target size.
export const OME_RENDER_MAX_SIZE = 2048;
export const OME_RENDER_PASSTHROUGH_SIZE = 2560;

export type OmeRenderTarget = {
    level: number;
    maxSize?: number;
};

export const selectOmeRenderTarget = (metadata: OmeImageMetadata): OmeRenderTarget => {
    const levels = [...(metadata.pyramid_levels ?? [])].sort((left, right) => left.level - right.level);

    if (levels.length === 0) {
        const maxDim = Math.max(metadata.size_x, metadata.size_y);

        return maxDim <= OME_RENDER_PASSTHROUGH_SIZE ? { level: 0 } : { level: 0, maxSize: OME_RENDER_MAX_SIZE };
    }

    // Levels are sorted finest (0) -> coarsest (N-1). Pick the coarsest level that still meets OME_RENDER_MAX_SIZE
    // so large pyramidal slides avoid decoding full-resolution tiles; fall back to level 0 for small images.
    const candidates = levels.filter(({ width, height }) => Math.max(width, height) >= OME_RENDER_MAX_SIZE);
    const chosen = candidates.length > 0 ? candidates[candidates.length - 1] : levels[0];
    const chosenMaxDim = Math.max(chosen.width, chosen.height);

    return chosenMaxDim <= OME_RENDER_PASSTHROUGH_SIZE
        ? { level: chosen.level }
        : { level: chosen.level, maxSize: OME_RENDER_MAX_SIZE };
};
