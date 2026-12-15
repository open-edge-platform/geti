// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from 'react';

import type { Media } from '@/api/types';
import * as actualSegmentAnything from '@geti-ui/smart-tools/segment-anything' with { rstest: 'importActual' };
import type { QueryClient } from '@tanstack/react-query';
import { waitFor } from '@testing-library/react';
import { getMockedMediaImage, getMockedOmeImage, getMockedOmePlane } from 'mocks/mock-media';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';
import { renderHook } from 'test-utils/render';

import { http } from '../../../../api/utils';
import { server } from '../../../../msw-node-setup';
import { createQueryClient } from '../../../../query-client/query-client';
import { SelectedMediaItemProvider } from '../../selected-media-item-provider.component';
import { OperationTimeoutError } from '../../smart-tools/execute-with-timeout';
import { SAM_DECODER_TIMEOUT_MS } from '../../smart-tools/sam-timeouts';
import type { SegmentAnythingRemoteInstance } from '../../smart-tools/use-segment-anything-worker.hook';
import { SEGMENT_ANYTHING_ENCODING_QUERY_KEY_PREFIX, useSegmentAnythingModel } from './use-segment-anything.hook';

// Mock only browser/WASM boundaries unavailable in jsdom (binary ONNX tensor decoding and the Web Worker).
rs.mock('@geti-ui/smart-tools/segment-anything', () => ({
    ...actualSegmentAnything,
    parseEncoding: () => ({}),
}));

const restartWorker = rs.fn();
let mockedWorkerModel: SegmentAnythingRemoteInstance | undefined;

rs.mock('../../smart-tools/use-segment-anything-worker.hook', () => ({
    useSegmentAnythingWorker: () => ({ data: mockedWorkerModel, isError: false, isLoading: false, error: null }),
    useRestartSegmentAnythingWorker: () => restartWorker,
}));

const requestedEmbeddings = rs.fn();

const renderSegmentAnything = (mediaItem: Media, nextMediaItem?: Media, queryClient?: QueryClient) =>
    renderHook(() => useSegmentAnythingModel({ nextMediaItem }), {
        queryClient,
        wrapper: ({ children }: { children: ReactNode }) => (
            <SelectedMediaItemProvider mediaItem={mediaItem}>{children}</SelectedMediaItemProvider>
        ),
    });

describe('useSegmentAnythingModel encoding request', () => {
    beforeEach(() => {
        mockedWorkerModel = undefined;
        restartWorker.mockReset();
        requestedEmbeddings.mockReset();
        server.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(getMockedProject())),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/embeddings', ({ request }) => {
                const { pathname, searchParams } = new URL(request.url);
                requestedEmbeddings(pathname, Object.fromEntries(searchParams));

                return new HttpResponse(new ArrayBuffer(8), {
                    headers: { 'Content-Type': 'application/octet-stream' },
                });
            })
        );
    });

    afterEach(() => {
        rs.useRealTimers();
    });

    it('requests the embeddings of an OME plane with its z and t indexes', async () => {
        const plane = getMockedOmePlane({ id: 'ome-1', z_index: 4, t_index: 2 });

        renderSegmentAnything(plane);

        await waitFor(() => expect(requestedEmbeddings).toHaveBeenCalledTimes(1));
        expect(requestedEmbeddings).toHaveBeenCalledWith('/api/projects/123/dataset/media/ome-1/embeddings', {
            z: '4',
            t: '2',
        });
    });

    it('requests the embeddings of a plain image without z and t', async () => {
        renderSegmentAnything(getMockedMediaImage({ id: 'image-1' }));

        await waitFor(() => expect(requestedEmbeddings).toHaveBeenCalledTimes(1));
        expect(requestedEmbeddings).toHaveBeenCalledWith('/api/projects/123/dataset/media/image-1/embeddings', {});
    });

    it('prefetches the embeddings of the next OME plane', async () => {
        renderSegmentAnything(
            getMockedOmePlane({ id: 'ome-1', z_index: 0, t_index: 0 }),
            getMockedOmePlane({ id: 'ome-2', z_index: 1, t_index: 0 })
        );

        await waitFor(() => expect(requestedEmbeddings).toHaveBeenCalledTimes(2));
        expect(requestedEmbeddings).toHaveBeenLastCalledWith('/api/projects/123/dataset/media/ome-2/embeddings', {
            z: '1',
            t: '0',
        });
    });

    it('does not request the embeddings of an OME image container, which has no plane to encode', async () => {
        const queryClient = createQueryClient();

        const { result } = renderSegmentAnything(
            getMockedOmePlane({ id: 'ome-1', z_index: 0, t_index: 0 }),
            getMockedOmeImage({ id: 'ome-2' }),
            queryClient
        );

        await waitFor(() => expect(result.current?.isLoading).toBe(false));

        // The container is never registered as an encoding query, so the current encoding is the only one.
        const encodingQueries = queryClient
            .getQueryCache()
            .findAll({ queryKey: SEGMENT_ANYTHING_ENCODING_QUERY_KEY_PREFIX });
        expect(encodingQueries).toHaveLength(1);
        expect(requestedEmbeddings).toHaveBeenCalledTimes(1);
    });

    it('restarts the worker when decoding times out', async () => {
        const model = {
            processDecoder: rs.fn(() => new Promise(() => undefined)),
        } as unknown as SegmentAnythingRemoteInstance;
        mockedWorkerModel = model;

        const { result } = renderSegmentAnything(getMockedMediaImage({ id: 'image-1' }));

        await waitFor(() => expect(result.current.isLoading).toBe(false));

        rs.useFakeTimers();

        const decodePromise = result.current.decodingQueryFn([{ x: 10, y: 20, positive: true }]);
        const expectation = expect(decodePromise).rejects.toBeInstanceOf(OperationTimeoutError);

        await rs.advanceTimersByTimeAsync(SAM_DECODER_TIMEOUT_MS + 1);
        await expectation;

        expect(restartWorker).toHaveBeenCalledTimes(1);
        expect(restartWorker).toHaveBeenCalledWith(model);
    });

    it('does not restart the worker for non-timeout decoding errors', async () => {
        const model = {
            processDecoder: rs.fn().mockRejectedValue(new Error('Invalid prompt')),
        } as unknown as SegmentAnythingRemoteInstance;
        mockedWorkerModel = model;

        const { result } = renderSegmentAnything(getMockedMediaImage({ id: 'image-1' }));

        await waitFor(() => expect(result.current.isLoading).toBe(false));

        await expect(result.current.decodingQueryFn([{ x: 10, y: 20, positive: true }])).rejects.toThrow(
            'Invalid prompt'
        );
        expect(restartWorker).not.toHaveBeenCalled();
    });
});
