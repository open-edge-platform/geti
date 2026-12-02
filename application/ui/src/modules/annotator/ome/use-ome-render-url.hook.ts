// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { MediaOmeImage, MediaOmePlane } from '@/api/types';
import { useQuery } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { isOmePlane } from '../../../shared/media-item-utils';
import { getOmeRenderUrl } from '../../../shared/media-url.utils';
import { omeImageInfoQueryOptions } from './api/use-ome-queries';
import { selectOmeRenderTarget } from './ome-render.utils';

export const useOmeRenderUrl = (mediaItem: MediaOmeImage | MediaOmePlane) => {
    const projectId = useProjectIdentifier();
    const { data: omeInfo, isPending, isError } = useQuery(omeImageInfoQueryOptions(projectId, mediaItem.id));

    if (omeInfo === undefined) {
        return {
            renderUrl: null,
            isLoadingMetadata: isPending,
            hasMetadataError: isError,
        };
    }

    const { level, maxSize } = selectOmeRenderTarget(omeInfo, 'settled');
    const renderUrl = getOmeRenderUrl(projectId, {
        id: mediaItem.id,
        z_index: isOmePlane(mediaItem) ? mediaItem.z_index : 0,
        t_index: isOmePlane(mediaItem) ? mediaItem.t_index : 0,
        level,
        maxSize,
    });

    return {
        renderUrl,
        isLoadingMetadata: false,
        hasMetadataError: false,
    };
};
