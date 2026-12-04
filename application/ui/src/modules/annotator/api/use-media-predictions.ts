// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { fetchClient } from '@/api';
import type { PredictionDTO, PredictionPlaneRangePayload, PredictionVideoRangePayload } from '@/api/types';
import { queryOptions, useIsFetching, useQuery } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { EMPTY_LABEL_ID } from '../../../shared/labels';
import { getMediaItemPredictionPlaneRange, getMediaItemPredictionRange } from '../../../shared/media-item-utils';
import { getModelIdentifierPayload, SelectableModel } from '../../../shared/selectable-model';
import { usePredictionSetup } from '../predictions-setup-provider.component';
import { useSelectedMediaItem } from '../selected-media-item-provider.component';
import { PREDICTION_CHUNK_SIZE, PREDICTION_FRAME_SKIP } from '../video-player/api/prediction-constants';
import { getVideoFrameRangeIndexes } from '../video-player/api/utils';
import { useVideoPlayerContext } from '../video-player/video-player-provider.component';

// Prefix matching every prediction query of a project, so callers can cancel them all at once.
export const getMediaPredictionsQueryKeyPrefix = (projectId: string) => [projectId, 'media-predictions'];

interface MediaPredictionsParams {
    mediaId: string;
    selectedModel: SelectableModel | undefined;
    device: string;
    confidenceThreshold: number | null;
    range?: PredictionVideoRangePayload | null;
    planeRange?: PredictionPlaneRangePayload | null;
}

interface MediaPredictionsQueryOptionsParams extends MediaPredictionsParams {
    projectId: string;
}

interface UseMediaPredictionsParams extends MediaPredictionsParams {
    enabled?: boolean;
}

export const mediaPredictionsQueryOptions = ({
    projectId,
    selectedModel,
    mediaId,
    device,
    confidenceThreshold,
    range = null,
    planeRange = null,
}: MediaPredictionsQueryOptionsParams) =>
    queryOptions({
        queryKey: [
            ...getMediaPredictionsQueryKeyPrefix(projectId),
            mediaId,
            device,
            selectedModel,
            confidenceThreshold,
            range,
            planeRange,
        ],
        queryFn: async ({ signal }) => {
            if (selectedModel === undefined) return [];

            const response = await fetchClient.POST('/api/projects/{project_id}/dataset/media:predict', {
                signal,
                params: { path: { project_id: projectId } },
                body: {
                    ...getModelIdentifierPayload(selectedModel),
                    device,
                    confidence_threshold: confidenceThreshold,
                    media: [
                        planeRange !== null
                            ? { media_id: mediaId, plane_range: planeRange }
                            : { media_id: mediaId, range },
                    ],
                },
            });

            if (response.error) return [];

            const predictions = response.data?.predictions ?? [];

            return predictions.map((predictionItem) => {
                if ((predictionItem.prediction ?? []).length === 0) {
                    return {
                        ...predictionItem,
                        prediction: [
                            {
                                shape: { type: 'full_image' },
                                labels: [{ id: EMPTY_LABEL_ID }],
                                confidences: [1],
                            } satisfies PredictionDTO,
                        ],
                    };
                }

                return predictionItem;
            });
        },
        staleTime: 1000 * 60 * 5,
        enabled: selectedModel !== undefined,
    });

export const useMediaPredictions = ({ enabled = true, ...params }: UseMediaPredictionsParams) => {
    const projectId = useProjectIdentifier();
    const options = mediaPredictionsQueryOptions({ projectId, ...params });

    return useQuery({ ...options, enabled: options.enabled && enabled });
};

export const useIsFetchingMediaPredictions = (params: MediaPredictionsParams) => {
    const projectId = useProjectIdentifier();
    const { queryKey } = mediaPredictionsQueryOptions({ projectId, ...params });

    return useIsFetching({ queryKey, exact: true }) > 0;
};

export const useIsFetchingCurrentRangeFramesPredictions = (mediaId: string) => {
    const { selectedModel, selectedDevice, confidenceThreshold } = usePredictionSetup();
    const videoContext = useVideoPlayerContext();

    const frameNumber = videoContext?.videoFrame.frame_number ?? 0;
    const frameCount = videoContext?.videoFrame.frame_count ?? 1;

    // Exact query key for the range chunk covering the current frame (video only)
    const { startFrameIndex, endFrameIndex } = getVideoFrameRangeIndexes({
        frames: frameCount - 1,
        frameSkip: PREDICTION_FRAME_SKIP,
        frameNumber,
        chunkSize: PREDICTION_CHUNK_SIZE,
    });

    return useIsFetchingMediaPredictions({
        mediaId,
        selectedModel,
        device: selectedDevice,
        confidenceThreshold,
        range: { stride: PREDICTION_FRAME_SKIP, start_frame: startFrameIndex, end_frame: endFrameIndex },
    });
};

const useIsFetchingCurrentFramePredictions = (mediaId: string) => {
    const { selectedModel, selectedDevice, confidenceThreshold } = usePredictionSetup();
    const { mediaItem } = useSelectedMediaItem();

    return useIsFetchingMediaPredictions({
        mediaId,
        selectedModel,
        device: selectedDevice,
        confidenceThreshold,
        range: getMediaItemPredictionRange(mediaItem),
        planeRange: getMediaItemPredictionPlaneRange(mediaItem),
    });
};

export const useIsFetchingPredictions = (mediaId: string) => {
    const videoContext = useVideoPlayerContext();

    const isPlaying = videoContext?.videoControls.isPlaying === true;

    const isFetchingRange = useIsFetchingCurrentRangeFramesPredictions(mediaId);
    const isFetchingSingleFrame = useIsFetchingCurrentFramePredictions(mediaId);

    return isPlaying ? isFetchingRange : isFetchingSingleFrame;
};
