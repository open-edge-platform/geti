// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Media } from '@/api/types';
import { usePrefetchQuery } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { mediaPredictionsQueryOptions } from '../../../modules/annotator/api/use-media-predictions';
import { usePredictionSetup } from '../../../modules/annotator/predictions-setup-provider.component';
import { getMediaItemPredictionPlaneRange, getMediaItemPredictionRange } from '../../../shared/media-item-utils';

export const useNextPredictionPrefetch = (nextMediaItem: Media) => {
    const projectId = useProjectIdentifier();
    const { selectedModel, selectedDevice, confidenceThreshold } = usePredictionSetup();

    usePrefetchQuery(
        mediaPredictionsQueryOptions({
            projectId,
            selectedModel,
            mediaId: nextMediaItem.id,
            device: selectedDevice,
            confidenceThreshold,
            range: getMediaItemPredictionRange(nextMediaItem),
            planeRange: getMediaItemPredictionPlaneRange(nextMediaItem),
        })
    );
};
