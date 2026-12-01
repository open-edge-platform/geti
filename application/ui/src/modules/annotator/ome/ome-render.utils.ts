// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { OmeImageMetadata } from '@/api/types';

import { parseOmePyramidLevels } from './ome-metadata.utils';

// Keep renders well inside the backend's 384 MiB working-memory budget while avoiding unnecessary resampling
// when a native pyramid level is already close to the target size.
export const OME_SETTLED_MAX_SIZE = 2048;
export const OME_SETTLED_PASSTHROUGH_SIZE = 2560;
export const OME_PREVIEW_MAX_SIZE = 1024;
export const OME_PREVIEW_PASSTHROUGH_SIZE = 1280;

export type OmeRenderQuality = 'settled' | 'preview';

export interface OmeRenderTarget {
    level: number;
    maxSize?: number;
}

export const selectOmeRenderTarget = (metadata: OmeImageMetadata, quality: OmeRenderQuality): OmeRenderTarget => {
    const targetMaxSize = quality === 'preview' ? OME_PREVIEW_MAX_SIZE : OME_SETTLED_MAX_SIZE;
    const passthroughMaxSize = quality === 'preview' ? OME_PREVIEW_PASSTHROUGH_SIZE : OME_SETTLED_PASSTHROUGH_SIZE;
    const levels = parseOmePyramidLevels(metadata);

    if (levels.length === 0) {
        const maxDim = Math.max(metadata.size_x, metadata.size_y);

        return maxDim <= passthroughMaxSize ? { level: 0 } : { level: 0, maxSize: targetMaxSize };
    }

    // Levels are sorted finest (0) -> coarsest (N-1). Pick the coarsest level that still meets targetMaxSize
    // so large pyramidal slides avoid decoding full-resolution tiles; fall back to level 0 for small images.
    const candidates = levels.filter(({ width, height }) => Math.max(width, height) >= targetMaxSize);
    const chosen = candidates.length > 0 ? candidates[candidates.length - 1] : levels[0];
    const chosenMaxDim = Math.max(chosen.width, chosen.height);

    return chosenMaxDim <= passthroughMaxSize
        ? { level: chosen.level }
        : { level: chosen.level, maxSize: targetMaxSize };
};
