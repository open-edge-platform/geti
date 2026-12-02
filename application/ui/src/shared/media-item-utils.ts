// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type {
    Media,
    MediaImage,
    MediaOmeImage,
    MediaOmePlane,
    MediaVideo,
    MediaVideoFrame,
    PredictionPlaneRangePayload,
    PredictionVideoRangePayload,
} from '@/api/types';

import { getMediaBinaryUrl, getOmeRenderUrl } from './media-url.utils';

export const isVideo = (media: Pick<Media, 'type'> | undefined): media is MediaVideo => media?.type === 'video';

export const isVideoFrame = (media: Pick<Media, 'type'> | undefined): media is MediaVideoFrame =>
    media?.type === 'video_frame';

export const isImage = (media: Pick<Media, 'type'> | undefined): media is MediaImage => media?.type === 'image';

export const isOmeImage = (media: Pick<Media, 'type'> | undefined): media is MediaOmeImage =>
    media?.type === 'ome_image';

export const isOmePlane = (media: Pick<Media, 'type'> | undefined): media is MediaOmePlane =>
    media?.type === 'ome_plane';

export const isOme = (media: Pick<Media, 'type'> | undefined): media is MediaOmeImage | MediaOmePlane =>
    isOmeImage(media) || isOmePlane(media);

// Annotatable media is a single 2D picture that annotations and predictions refer to directly (an image,
// a video frame, or an OME plane). Containers (video, OME image) are resolved to a frame/plane first.
// Positive on purpose, so a new media type stays non-annotatable until it is added here.
export const isAnnotatableMedia = (
    media: Pick<Media, 'type'> | undefined
): media is MediaImage | MediaVideoFrame | MediaOmePlane => isImage(media) || isVideoFrame(media) || isOmePlane(media);

// The helpers below translate a media item (an image, a video frame, or an OME plane) into the shapes the API expects,
// so callers never branch on how each media type is addressed.

// Frames of the same video and planes of the same OME image share their parent's id.
export const getMediaItemKey = (media: Media): string => {
    if (isVideoFrame(media)) {
        return `${media.id}-${media.frame_number}`;
    }

    if (isOmePlane(media)) {
        return `${media.id}-z${media.z_index}-t${media.t_index}`;
    }

    return media.id;
};

// Query params for the endpoints that act on a single media item: binary, thumbnail, annotations and embeddings.
export const getMediaItemQueryParams = (media: Media): { frame_index?: number; z?: number; t?: number } | undefined => {
    if (isVideoFrame(media)) {
        return { frame_index: media.frame_number };
    }

    if (isOmePlane(media)) {
        return { z: media.z_index, t: media.t_index };
    }

    return undefined;
};

export const getMediaItemBinaryUrl = (projectId: string, media: Media): string => {
    if (isOmePlane(media)) {
        return getOmeRenderUrl(projectId, { id: media.id, z_index: media.z_index, t_index: media.t_index });
    }

    if (isOmeImage(media)) {
        return getOmeRenderUrl(projectId, { id: media.id, z_index: 0, t_index: 0 });
    }

    const url = getMediaBinaryUrl(projectId, media.id);
    const queryParams = getMediaItemQueryParams(media);

    if (queryParams === undefined) {
        return url;
    }

    const searchParams = new URLSearchParams(Object.entries(queryParams).map(([key, value]) => [key, String(value)]));

    return `${url}?${searchParams}`;
};

// Predictions are requested by range; a single video frame is a one-frame range. Every caller must build it here so
// that fetching, prefetching and "is fetching" checks share the same query key.
export const getMediaItemPredictionRange = (media: Media): PredictionVideoRangePayload | null =>
    isVideoFrame(media)
        ? { start_frame: media.frame_number, end_frame: media.frame_number, stride: media.frame_stride }
        : null;

export const getMediaItemPredictionPlaneRange = (media: Media): PredictionPlaneRangePayload | null => {
    if (isOmePlane(media)) {
        return {
            z: { start: media.z_index, end: media.z_index, stride: 1 },
            t: { start: media.t_index, end: media.t_index, stride: 1 },
        };
    }

    if (isOmeImage(media)) {
        return {
            z: { start: 0, end: 0, stride: 1 },
            t: { start: 0, end: 0, stride: 1 },
        };
    }

    return null;
};
