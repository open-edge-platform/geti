// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useRef } from 'react';

import { $api } from '@/api';
import type { OmeChannelSetting, OmeChannelView } from '@/api/types';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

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

export const useOmeChannelView = (mediaId: string, enabled = true) => {
    const projectId = useProjectIdentifier();
    const infoQuery = useQuery({ ...omeImageInfoQueryOptions(projectId, mediaId), enabled });
    const channelViewQuery = useQuery({ ...omeChannelViewQueryOptions(projectId, mediaId), enabled });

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
