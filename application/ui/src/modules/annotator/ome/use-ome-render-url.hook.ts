// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Media } from '@/api/types';
import { useQuery } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { isOmeImage, isOmePlane } from '../../../shared/media-item-utils';
import { getOmeRenderUrl } from '../../../shared/media-url.utils';
import { omeImageInfoQueryOptions } from './api/use-ome-queries';
import { selectOmeRenderTarget } from './ome-render.utils';

export const useOmeRenderUrl = (mediaItem: Media) => {
    const projectId = useProjectIdentifier();
    const isOme = isOmePlane(mediaItem) || isOmeImage(mediaItem);
    const {
        data: omeInfo,
        isPending,
        isError,
    } = useQuery({
        ...omeImageInfoQueryOptions(projectId, mediaItem.id),
        enabled: isOme,
    });

    if (!isOme || omeInfo === undefined) {
        return {
            isOme,
            renderUrl: null,
            isLoadingMetadata: isOme && isPending,
            hasMetadataError: isOme && isError,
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
        isOme: true,
        renderUrl,
        isLoadingMetadata: false,
        hasMetadataError: false,
    };
};
