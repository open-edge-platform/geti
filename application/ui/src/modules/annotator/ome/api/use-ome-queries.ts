// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { $api, ApiError, fetchClient } from '@/api';
import type { OmeChannelSetting, OmeChannelView } from '@/api/types';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { getQueryKey } from '../../../../query-client/query-client';
import { normalizeOmeChannelSettings } from '../ome-metadata.utils';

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
        isDefault: channelViewQuery.data?.is_default ?? true,
        isPending: infoQuery.isPending || channelViewQuery.isPending,
        isError: infoQuery.isError || channelViewQuery.isError,
    };
};

export const useOmeChannelViewMutations = (mediaId: string) => {
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();
    const scope = { id: `ome-channel-view:${projectId}:${mediaId}` };
    const mutationKey = [scope.id];
    // A reopened toolbar can queue another edit while the previous one is still saving.
    const isLastPendingMutation = () => queryClient.isMutating({ mutationKey, exact: true }) === 1;

    const { mutate, isPending } = useMutation({
        mutationKey,
        scope,
        mutationFn: async (settings: OmeChannelSetting[] | null): Promise<OmeChannelView> => {
            const path = { project_id: projectId, media_id: mediaId };
            const { data, error } =
                settings === null
                    ? await fetchClient.DELETE('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', {
                          params: { path },
                      })
                    : await fetchClient.PUT('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', {
                          params: { path },
                          body: { settings },
                      });

            if (data === undefined) {
                throw new ApiError(error);
            }

            return data;
        },
        onMutate: (settings) => {
            const path = { project_id: projectId, media_id: mediaId };
            const queryKey = omeChannelViewQueryOptions(projectId, mediaId).queryKey;
            const embeddingsQueryKey = getQueryKey([
                'get',
                '/api/projects/{project_id}/dataset/media/{media_id}/embeddings',
                { params: { path } },
            ]);

            if (settings !== null) {
                queryClient.setQueryData<OmeChannelView>(queryKey, { settings, is_default: false });
            }
            void queryClient.cancelQueries({ queryKey });

            return { queryKey, embeddingsQueryKey };
        },
        onSuccess: (data, _settings, context) => {
            if (context !== undefined && isLastPendingMutation()) {
                queryClient.setQueryData(context.queryKey, data);
            }
        },
        onError: (_error, _settings, context) => {
            if (context !== undefined && isLastPendingMutation()) {
                void queryClient.invalidateQueries({ queryKey: context.queryKey });
            }
        },
        onSettled: (_data, _error, _settings, context) => {
            if (context !== undefined && isLastPendingMutation()) {
                // Backend SAM embeddings are encoded from the saved display channel view.
                void queryClient.invalidateQueries({ queryKey: context.embeddingsQueryKey });
            }
        },
    });

    return {
        saveChannelView: (settings: OmeChannelSetting[]) => mutate(settings),
        resetChannelView: () => mutate(null),
        isPending,
    };
};
