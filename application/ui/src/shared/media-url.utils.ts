// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { API_BASE_URL } from '@/api';
import type { OmeChannelSetting } from '@/api/types';

// Use plain string concatenation instead of `new URL(path, base)`. The latter
// requires an absolute base, but `API_BASE_URL` is an empty string when the UI
// is served from the same origin as the backend (the default in Docker).
const apiPath = (path: string) => `${API_BASE_URL.replace(/\/$/, '')}/api/${path}`;

export const getProjectThumbnailUrl = (projectId: string) => apiPath(`projects/${projectId}/thumbnail`);

const getMediaBaseUrl = (projectId: string, itemId: string) => apiPath(`projects/${projectId}/dataset/media/${itemId}`);

const getDatasetRevisionItemBaseUrl = (projectId: string, datasetRevisionId: string, itemId: string) =>
    apiPath(`projects/${projectId}/dataset_revisions/${datasetRevisionId}/items/${itemId}`);

export const getThumbnailUrl = (projectId: string, itemId: string) => `${getMediaBaseUrl(projectId, itemId)}/thumbnail`;

export const getMediaBinaryUrl = (projectId: string, itemId: string) => `${getMediaBaseUrl(projectId, itemId)}/binary`;

export const getMediaDownloadUrl = (projectId: string, itemId: string) =>
    `${getMediaBaseUrl(projectId, itemId)}/binary?raw=true`;

export const getDatasetRevisionItemBinaryUrl = (projectId: string, datasetRevisionId: string, itemId: string) =>
    `${getDatasetRevisionItemBaseUrl(projectId, datasetRevisionId, itemId)}/binary?display=true`;

export const getDatasetRevisionThumbnailUrl = (projectId: string, datasetRevisionId: string, itemId: string) =>
    `${getDatasetRevisionItemBaseUrl(projectId, datasetRevisionId, itemId)}/thumbnail`;

export const getVideoFrameThumbnailUrl = (projectId: string, itemId: string, frameNumber: number) =>
    `${getMediaBaseUrl(projectId, itemId)}/thumbnail?frame_index=${frameNumber}`;

const formatWindowBound = (value: number, isFloatPixelType: boolean): number =>
    isFloatPixelType ? Number(value.toPrecision(4)) : Math.round(value);

const formatChannelWindow = (windowMin: number, windowMax: number, isFloatPixelType: boolean): [number, number] => {
    const min = formatWindowBound(windowMin, isFloatPixelType);
    const roundedMax = formatWindowBound(windowMax, isFloatPixelType);

    if (roundedMax > min) {
        return [min, roundedMax];
    }

    if (!isFloatPixelType) {
        return [min, min + 1];
    }

    // Preserve strict `min < max` when precision rounding collapses a narrow float window.
    return windowMax > windowMin ? [windowMin, windowMax] : [min, min + Number.EPSILON];
};

type OmeRenderUrlOptions = {
    id: string;
    z_index: number;
    t_index: number;
    level?: number;
    maxSize?: number;
    channels?: OmeChannelSetting[];
    isFloat?: boolean;
};

// `c` overrides the stored channel view with `<index>|<min>:<max>$<RRGGBB>` per shown channel.
// Omitting `channels` omits `c` so the server renders the stored/default view; passing all-disabled channels sets `c=`.
export const getOmeRenderUrl = (
    projectId: string,
    { id, z_index, t_index, level, maxSize, channels, isFloat = false }: OmeRenderUrlOptions
) => {
    const searchParams = new URLSearchParams({ z: String(z_index), t: String(t_index) });

    if (level !== undefined) {
        searchParams.set('level', String(level));
    }

    if (maxSize !== undefined) {
        searchParams.set('max_size', String(maxSize));
    }

    if (channels !== undefined) {
        const c = channels
            .filter(({ enabled }) => enabled)
            .sort((left, right) => left.channel - right.channel)
            .map(({ channel, window_min, window_max, color }) => {
                const [min, max] = formatChannelWindow(window_min, window_max, isFloat);

                return `${channel}|${min}:${max}$${color.replace('#', '').toUpperCase()}`;
            })
            .join(',');

        searchParams.set('c', c);
    }

    return `${getMediaBaseUrl(projectId, id)}/render?${searchParams}`;
};
