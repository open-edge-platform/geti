// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useMemo, useRef } from 'react';

import { $api, ApiError, fetchClient } from '@/api';
import type { AnnotatedOmePlane, OmeChannelSetting, OmeChannelView } from '@/api/types';
import { toast } from '@/components/toast/toast.component';
import { useTranslation } from '@/i18n';
import { queryOptions, useQueryClient, type QueryKey } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { getQueryKey } from '../../../../query-client/query-client';

const PLANES_PAGE_LIMIT = 100;

const getOmePlanesQueryKey = (projectId: string, mediaId: string): QueryKey =>
    getQueryKey([
        'get',
        '/api/projects/{project_id}/dataset/media/{media_id}/planes',
        { params: { path: { project_id: projectId, media_id: mediaId } } },
    ]);

export const omeImageInfoQueryOptions = (projectId: string, mediaId: string) => ({
    ...$api.queryOptions('get', '/api/projects/{project_id}/dataset/media/{media_id}/ome', {
        params: { path: { project_id: projectId, media_id: mediaId } },
    }),
    // OME structural metadata is immutable for the lifetime of the uploaded container.
    staleTime: Infinity,
});

export const omeChannelViewQueryOptions = (projectId: string, mediaId: string) => ({
    ...$api.queryOptions('get', '/api/projects/{project_id}/dataset/media/{media_id}/channel-view', {
        params: { path: { project_id: projectId, media_id: mediaId } },
    }),
    staleTime: Infinity,
});

export const omeAllAnnotatedPlanesQueryOptions = (projectId: string, mediaId: string) =>
    queryOptions({
        queryKey: getOmePlanesQueryKey(projectId, mediaId),
        queryFn: async ({ signal }): Promise<{ items: AnnotatedOmePlane[]; total: number }> => {
            const items: AnnotatedOmePlane[] = [];
            let offset = 0;
            let total = 0;

            while (true) {
                const { data, error } = await fetchClient.GET(
                    '/api/projects/{project_id}/dataset/media/{media_id}/planes',
                    {
                        signal,
                        params: {
                            path: { project_id: projectId, media_id: mediaId },
                            query: { limit: PLANES_PAGE_LIMIT, offset },
                        },
                    }
                );

                if (error !== undefined || data === undefined) {
                    throw new ApiError(error ?? { detail: `Failed to load OME planes for media ${mediaId}` });
                }

                total = data.pagination.total;
                items.push(...data.items);

                if (data.items.length === 0 || items.length >= total) {
                    break;
                }

                offset += data.items.length;
            }

            return { items, total };
        },
        staleTime: Infinity,
    });

export const omeRenderBlobQueryOptions = (mediaId: string, renderUrl: string | null) =>
    queryOptions({
        queryKey: ['ome-render', mediaId, renderUrl] as const,
        queryFn: async ({ signal }): Promise<Blob> => {
            if (renderUrl === null) {
                throw new Error('OME render URL is not ready');
            }

            const response = await fetch(renderUrl, { signal, priority: 'high' });

            if (!response.ok) {
                throw new Error(`Failed to render OME plane: ${response.status} ${response.statusText}`);
            }

            return response.blob();
        },
        enabled: renderUrl !== null,
        staleTime: Infinity,
        // Keep browser HTTP cache as the source of truth for rendered PNGs instead of retaining blobs in memory.
        gcTime: 0,
        retry: 0,
    });

export const useSetOmeChannelView = (mediaId: string) => {
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();
    const { t } = useTranslation();
    const channelViewQueryKey = useMemo(
        () => omeChannelViewQueryOptions(projectId, mediaId).queryKey,
        [mediaId, projectId]
    );
    const snapshotsRef = useRef(new Map<OmeChannelSetting[], OmeChannelView | undefined>());

    const { mutate, isPending } = $api.useMutation(
        'put',
        '/api/projects/{project_id}/dataset/media/{media_id}/channel-view',
        {
            meta: {
                error: { notify: () => false },
            },
            onError: (_error, variables) => {
                const previousView = snapshotsRef.current.get(variables.body.settings);
                snapshotsRef.current.delete(variables.body.settings);

                if (previousView !== undefined) {
                    queryClient.setQueryData(channelViewQueryKey, previousView);
                }

                toast({ type: 'error', message: t('annotator.ome.saveChannelViewError') });
            },
            onSuccess: (data, variables) => {
                snapshotsRef.current.delete(variables.body.settings);
                queryClient.setQueryData(channelViewQueryKey, data);
            },
        }
    );

    const saveChannelView = useCallback(
        (settings: OmeChannelSetting[]) => {
            const previousView = queryClient.getQueryData<OmeChannelView>(channelViewQueryKey);
            snapshotsRef.current.set(settings, previousView);

            // Update cache synchronously before calling `mutate` so clearing preview state in the same batch
            // immediately builds the settled render URL with the new settings (no intermediate stale fetch).
            queryClient.setQueryData<OmeChannelView>(channelViewQueryKey, {
                settings,
                is_default: false,
            });
            void queryClient.cancelQueries({ queryKey: channelViewQueryKey });

            mutate({
                params: { path: { project_id: projectId, media_id: mediaId } },
                body: { settings },
            });
        },
        [channelViewQueryKey, mediaId, mutate, projectId, queryClient]
    );

    return { saveChannelView, isSaving: isPending };
};
