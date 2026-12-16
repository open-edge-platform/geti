// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect } from 'react';

import type { Media } from '@/api/types';
import { useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { isOmeImage, isOmePlane } from '../../../shared/media-item-utils';
import { omeChannelViewQueryOptions, omeImageInfoQueryOptions } from '../ome/api/use-ome-queries';
import { annotationsQueryOptions, revisionAnnotationsQueryOptions } from '../shell/api/use-annotations-query';
import { loadImageQueryOptions } from './use-load-image-query.hook';

// Fetching the annotations dominates the transition between media items, and the media binary queues behind it
export const usePrefetchMediaItem = (mediaItem: Media | undefined, datasetRevisionId?: string) => {
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();

    useEffect(() => {
        if (mediaItem === undefined) {
            return;
        }

        if (isOmeImage(mediaItem)) {
            void queryClient.prefetchQuery(omeImageInfoQueryOptions(projectId, mediaItem.id));
            void queryClient.prefetchQuery(omeChannelViewQueryOptions(projectId, mediaItem.id));
            void queryClient.prefetchQuery(
                annotationsQueryOptions(projectId, { ...mediaItem, type: 'ome_plane', z_index: 0, t_index: 0 })
            );
            return;
        }

        if (datasetRevisionId !== undefined) {
            void queryClient.prefetchQuery(revisionAnnotationsQueryOptions(projectId, datasetRevisionId, mediaItem.id));
        } else {
            void queryClient.prefetchQuery(annotationsQueryOptions(projectId, mediaItem));
        }

        if (!isOmePlane(mediaItem)) {
            void queryClient.prefetchQuery(loadImageQueryOptions(projectId, mediaItem));
        }
    }, [mediaItem, projectId, queryClient, datasetRevisionId]);
};
