// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Media } from '@/api/types';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { isOme, isOmePlane } from '../../../shared/media-item-utils';
import { getOmeRenderUrl } from '../../../shared/media-url.utils';
import { useOmeChannelView } from './api/use-ome-queries';
import { isFloatOmePixelType } from './ome-metadata.utils';
import { selectOmeRenderTarget } from './ome-render.utils';

export const useOmeRenderUrl = (mediaItem: Media) => {
    const projectId = useProjectIdentifier();
    const isOmeMedia = isOme(mediaItem);
    const { omeInfo, savedSettings, isPending, isError } = useOmeChannelView(mediaItem.id, isOmeMedia);

    if (!isOmeMedia || omeInfo === undefined || savedSettings === undefined) {
        return {
            renderUrl: null,
            isLoadingMetadata: isOmeMedia && isPending,
            hasMetadataError: isOmeMedia && isError,
        };
    }

    const { level, maxSize } = selectOmeRenderTarget(omeInfo);
    const renderUrl = getOmeRenderUrl(projectId, {
        id: mediaItem.id,
        z_index: isOmePlane(mediaItem) ? mediaItem.z_index : 0,
        t_index: isOmePlane(mediaItem) ? mediaItem.t_index : 0,
        level,
        maxSize,
        channels: savedSettings,
        isFloat: isFloatOmePixelType(omeInfo.pixel_type),
    });

    return {
        renderUrl,
        isLoadingMetadata: false,
        hasMetadataError: false,
    };
};
