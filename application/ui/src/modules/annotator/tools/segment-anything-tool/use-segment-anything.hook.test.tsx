// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Media } from '@/api/types';
import * as actualSegmentAnything from '@geti-ui/smart-tools/segment-anything' with { rstest: 'importActual' };
import type { QueryClient } from '@tanstack/react-query';
import { waitFor } from '@testing-library/react';
import { getMockedMediaImage, getMockedOmeImage, getMockedOmePlane } from 'mocks/mock-media';
import { HttpResponse } from 'msw';
import { renderHook } from 'test-utils/render';

import { http } from '../../../../api/utils';
import { server } from '../../../../msw-node-setup';
import { createQueryClient } from '../../../../query-client/query-client';
import { useSelectedMediaItem } from '../../selected-media-item-provider.component';
import { SEGMENT_ANYTHING_ENCODING_QUERY_KEY_PREFIX, useSegmentAnythingModel } from './use-segment-anything.hook';

const PROJECT_ID = 'project-123';

rs.mock('@geti-ui/smart-tools/segment-anything', () => ({
    ...actualSegmentAnything,
    parseEncoding: () => ({}),
}));

rs.mock('hooks/use-project-identifier.hook', () => ({ useProjectIdentifier: () => PROJECT_ID }));

rs.mock('hooks/api/project.hook', () => ({
    useProject: () => ({ data: { task: { task_type: 'segmentation' } } }),
}));

rs.mock('../../smart-tools/use-segment-anything-worker.hook', () => ({
    useSegmentAnythingWorker: () => ({ data: undefined, isError: false, isLoading: false, error: null }),
}));

rs.mock('../../selected-media-item-provider.component', () => ({ useSelectedMediaItem: rs.fn() }));

const requestedEmbeddings = rs.fn();

const renderSegmentAnything = (mediaItem: Media, nextMediaItem?: Media, queryClient?: QueryClient) => {
    rs.mocked(useSelectedMediaItem).mockReturnValue({ mediaItem } as ReturnType<typeof useSelectedMediaItem>);

    return renderHook(() => useSegmentAnythingModel({ nextMediaItem }), { queryClient });
};

describe('useSegmentAnythingModel encoding request', () => {
    beforeEach(() => {
        requestedEmbeddings.mockReset();
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/embeddings', ({ request }) => {
                const { pathname, searchParams } = new URL(request.url);
                requestedEmbeddings(pathname, Object.fromEntries(searchParams));

                return new HttpResponse(new ArrayBuffer(8), {
                    headers: { 'Content-Type': 'application/octet-stream' },
                });
            })
        );
    });

    it('requests the embeddings of an OME plane with its z and t indexes', async () => {
        const plane = getMockedOmePlane({ id: 'ome-1', z_index: 4, t_index: 2 });

        renderSegmentAnything(plane);

        await waitFor(() => expect(requestedEmbeddings).toHaveBeenCalledTimes(1));
        expect(requestedEmbeddings).toHaveBeenCalledWith(`/api/projects/${PROJECT_ID}/dataset/media/ome-1/embeddings`, {
            z: '4',
            t: '2',
        });
    });

    it('requests the embeddings of a plain image without z and t', async () => {
        renderSegmentAnything(getMockedMediaImage({ id: 'image-1' }));

        await waitFor(() => expect(requestedEmbeddings).toHaveBeenCalledTimes(1));
        expect(requestedEmbeddings).toHaveBeenCalledWith(
            `/api/projects/${PROJECT_ID}/dataset/media/image-1/embeddings`,
            {}
        );
    });

    it('prefetches the embeddings of the next OME plane', async () => {
        renderSegmentAnything(
            getMockedOmePlane({ id: 'ome-1', z_index: 0, t_index: 0 }),
            getMockedOmePlane({ id: 'ome-2', z_index: 1, t_index: 0 })
        );

        await waitFor(() => expect(requestedEmbeddings).toHaveBeenCalledTimes(2));
        expect(requestedEmbeddings).toHaveBeenLastCalledWith(
            `/api/projects/${PROJECT_ID}/dataset/media/ome-2/embeddings`,
            { z: '1', t: '0' }
        );
    });

    it('does not request the embeddings of an OME image container, which has no plane to encode', async () => {
        const queryClient = createQueryClient();

        const { result } = renderSegmentAnything(
            getMockedOmePlane({ id: 'ome-1', z_index: 0, t_index: 0 }),
            getMockedOmeImage({ id: 'ome-2' }),
            queryClient
        );

        await waitFor(() => expect(result.current.isLoading).toBe(false));

        // The container is never registered as an encoding query, so the current encoding is the only one.
        const encodingQueries = queryClient
            .getQueryCache()
            .findAll({ queryKey: SEGMENT_ANYTHING_ENCODING_QUERY_KEY_PREFIX });
        expect(encodingQueries).toHaveLength(1);
        expect(requestedEmbeddings).toHaveBeenCalledTimes(1);
    });
});
