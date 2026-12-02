// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback } from 'react';

import { $api } from '@/api';
import type { OmeChannelSetting, OmeChannelView } from '@/api/types';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { normalizeOmeChannelSettings, parseOmeChannels } from '../ome-metadata.utils';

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

const getChannelPreviewQueryKey = (mediaId: string) => ['ome-channel-preview', mediaId] as const;

export const useOmeChannelPreview = (mediaId: string) => {
    const queryClient = useQueryClient();
    const { data } = useQuery<OmeChannelSetting[] | null>({
        queryKey: getChannelPreviewQueryKey(mediaId),
        queryFn: () => null,
        enabled: false,
        staleTime: Infinity,
    });

    const setPreview = useCallback(
        (settings: OmeChannelSetting[] | null) => {
            queryClient.setQueryData<OmeChannelSetting[] | null>(getChannelPreviewQueryKey(mediaId), settings);
        },
        [mediaId, queryClient]
    );

    return [data ?? null, setPreview] as const;
};

export const useOmeChannelView = (mediaId: string) => {
    const projectId = useProjectIdentifier();
    const infoQuery = useQuery(omeImageInfoQueryOptions(projectId, mediaId));
    const channelViewQuery = useQuery(omeChannelViewQueryOptions(projectId, mediaId));

    const omeInfo = infoQuery.data;
    const parsedChannels = omeInfo ? parseOmeChannels(omeInfo) : [];
    const savedSettings =
        omeInfo !== undefined && channelViewQuery.data !== undefined
            ? normalizeOmeChannelSettings(omeInfo, parsedChannels, channelViewQuery.data.settings)
            : undefined;

    return {
        omeInfo,
        parsedChannels,
        savedSettings,
        isPending: infoQuery.isPending || channelViewQuery.isPending,
        isError: infoQuery.isError || channelViewQuery.isError,
    };
};

export const useSetOmeChannelView = (mediaId: string) => {
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();
    const queryKey = omeChannelViewQueryOptions(projectId, mediaId).queryKey;

    const { mutate } = $api.useMutation('put', '/api/projects/{project_id}/dataset/media/{media_id}/channel-view', {
        onMutate: (variables) => {
            const previousView = queryClient.getQueryData<OmeChannelView>(queryKey);
            queryClient.setQueryData<OmeChannelView>(queryKey, {
                settings: variables.body.settings,
                is_default: false,
            });
            void queryClient.cancelQueries({ queryKey });

            return { previousView };
        },
        onError: (_error, _variables, context) => {
            const previousView = (context as { previousView?: OmeChannelView } | undefined)?.previousView;

            if (previousView !== undefined) {
                queryClient.setQueryData(queryKey, previousView);
            }
        },
        onSuccess: (data) => {
            queryClient.setQueryData(queryKey, data);
        },
    });

    return (settings: OmeChannelSetting[]) =>
        mutate({
            params: { path: { project_id: projectId, media_id: mediaId } },
            body: { settings },
        });
};
