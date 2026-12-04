// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useRef } from 'react';

import { $api, ApiError, fetchClient } from '@/api';
import type { AnnotatedOmePlane, OmeChannelSetting, OmeChannelView } from '@/api/types';
import { queryOptions, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { getQueryKey } from '../../../../query-client/query-client';
import { normalizeOmeChannelSettings } from '../ome-metadata.utils';

// Maximum page size accepted by the planes endpoint.
const OME_PLANES_PAGE_SIZE = 100;

export const omeImageInfoQueryOptions = (projectId: string, mediaId: string) =>
    $api.queryOptions(
        'get',
        '/api/projects/{project_id}/dataset/media/{media_id}/ome',
        { params: { path: { project_id: projectId, media_id: mediaId } } },
        // OME structural metadata is immutable for the lifetime of the uploaded container.
        { staleTime: Infinity }
    );

export const omeChannelViewQueryOptions = (projectId: string, mediaId: string) =>
    $api.queryOptions(
        'get',
        '/api/projects/{project_id}/dataset/media/{media_id}/channel-view',
        { params: { path: { project_id: projectId, media_id: mediaId } } },
        { staleTime: Infinity }
    );

// Every annotated plane of an OME image, across all pages. Its key is a prefix-match of the one invalidated when
// annotations are saved, so saving refreshes it.
const getOmeAnnotatedPlanesQueryKey = (projectId: string, mediaId: string): QueryKey =>
    getQueryKey([
        'get',
        '/api/projects/{project_id}/dataset/media/{media_id}/planes',
        { params: { path: { project_id: projectId, media_id: mediaId } } },
    ]);

export const omeAllAnnotatedPlanesQueryOptions = (projectId: string, mediaId: string) =>
    queryOptions({
        queryKey: getOmeAnnotatedPlanesQueryKey(projectId, mediaId),
        queryFn: async ({ signal }): Promise<AnnotatedOmePlane[]> => {
            const planes: AnnotatedOmePlane[] = [];
            let total = 0;

            do {
                const { data, error } = await fetchClient.GET(
                    '/api/projects/{project_id}/dataset/media/{media_id}/planes',
                    {
                        params: {
                            path: { project_id: projectId, media_id: mediaId },
                            query: { limit: OME_PLANES_PAGE_SIZE, offset: planes.length },
                        },
                        signal,
                    }
                );

                if (data === undefined) {
                    throw new ApiError(error);
                }

                planes.push(...data.items);
                total = data.pagination.total;

                // An empty page means the total is stale or wrong; stop instead of looping forever.
                if (data.items.length === 0) {
                    break;
                }
            } while (planes.length < total);

            return planes;
        },
    });

export const useOmeChannelView = (mediaId: string) => {
    const projectId = useProjectIdentifier();
    const infoQuery = useQuery(omeImageInfoQueryOptions(projectId, mediaId));
    const channelViewQuery = useQuery(omeChannelViewQueryOptions(projectId, mediaId));

    const omeInfo = infoQuery.data;
    const savedSettings =
        omeInfo !== undefined && channelViewQuery.data !== undefined
            ? normalizeOmeChannelSettings(omeInfo, channelViewQuery.data.settings)
            : undefined;

    return {
        omeInfo,
        savedSettings,
        isPending: infoQuery.isPending || channelViewQuery.isPending,
        isError: infoQuery.isError || channelViewQuery.isError,
    };
};

export const useSetOmeChannelView = (mediaId: string) => {
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();
    const latestSaveRef = useRef(0);

    const { mutate } = $api.useMutation('put', '/api/projects/{project_id}/dataset/media/{media_id}/channel-view', {
        scope: { id: `ome-channel-view:${projectId}:${mediaId}` },
        onMutate: (variables) => {
            const saveId = ++latestSaveRef.current;
            const queryKey = omeChannelViewQueryOptions(projectId, variables.params.path.media_id).queryKey;

            queryClient.setQueryData<OmeChannelView>(queryKey, {
                settings: variables.body.settings,
                is_default: false,
            });
            void queryClient.cancelQueries({ queryKey });

            return saveId;
        },
        onSuccess: (data, variables, saveId) => {
            if (saveId === latestSaveRef.current) {
                queryClient.setQueryData(
                    omeChannelViewQueryOptions(projectId, variables.params.path.media_id).queryKey,
                    data
                );
            }
        },
        onError: (_error, variables, saveId) => {
            if (saveId === latestSaveRef.current) {
                void queryClient.invalidateQueries({
                    queryKey: omeChannelViewQueryOptions(projectId, variables.params.path.media_id).queryKey,
                });
            }
        },
    });

    return (settings: OmeChannelSetting[]) =>
        mutate({
            params: { path: { project_id: projectId, media_id: mediaId } },
            body: { settings },
        });
};
