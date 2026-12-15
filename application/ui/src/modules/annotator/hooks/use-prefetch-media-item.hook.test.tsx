// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { waitFor } from '@testing-library/react';
import { getMockedMediaImage, getMockedOmeImage, getMockedOmePlane } from 'mocks/mock-media';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';
import { HttpResponse } from 'msw';
import { renderHook } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { usePrefetchMediaItem } from './use-prefetch-media-item.hook';

const mediaItem = getMockedMediaImage({ id: 'media-2' });

describe('usePrefetchMediaItem', () => {
    const setupAnnotationsHandler = () => {
        const requestedUrls: string[] = [];

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/annotations', ({ request }) => {
                requestedUrls.push(request.url);

                return HttpResponse.json({
                    media_id: mediaItem.id,
                    subset: 'training' as const,
                    user_reviewed: true,
                    prediction_model_id: null,
                    annotations: [],
                });
            })
        );

        return requestedUrls;
    };

    it('fetches the annotations of the media item ahead of time', async () => {
        const requestedUrls = setupAnnotationsHandler();

        renderHook(() => usePrefetchMediaItem(mediaItem));

        await waitFor(() => {
            expect(requestedUrls).toEqual([expect.stringContaining(mediaItem.id)]);
        });
    });

    it('prefetches OME metadata, channel view, and (z=0, t=0) annotations for an OME image container', async () => {
        const requestedUrls = setupAnnotationsHandler();
        const omeRequests: string[] = [];
        const omeImage = getMockedOmeImage({ id: 'ome-2' });

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', ({ request }) => {
                omeRequests.push(new URL(request.url).pathname);

                return HttpResponse.json(getMockedOmeImageMetadata());
            }),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', ({ request }) => {
                omeRequests.push(new URL(request.url).pathname);

                return HttpResponse.json({ settings: [], is_default: true });
            })
        );

        renderHook(() => usePrefetchMediaItem(omeImage));

        await waitFor(() => {
            expect(omeRequests).toEqual(
                expect.arrayContaining([
                    expect.stringContaining('/ome-2/ome'),
                    expect.stringContaining('/ome-2/channel-view'),
                ])
            );
            expect(requestedUrls).toHaveLength(1);
        });

        const annotationParams = new URL(requestedUrls[0]).searchParams;
        expect(annotationParams.get('z')).toBe('0');
        expect(annotationParams.get('t')).toBe('0');
    });

    it('prefetches plane-specific annotations for an OME plane', async () => {
        const requestedUrls = setupAnnotationsHandler();
        const omePlane = getMockedOmePlane({ id: 'ome-3', z_index: 5, t_index: 2 });

        renderHook(() => usePrefetchMediaItem(omePlane));

        await waitFor(() => {
            expect(requestedUrls).toHaveLength(1);
        });

        const annotationParams = new URL(requestedUrls[0]).searchParams;
        expect(annotationParams.get('z')).toBe('5');
        expect(annotationParams.get('t')).toBe('2');
    });

    it('does not fetch anything when there is no media item to prefetch', async () => {
        const requestedUrls = setupAnnotationsHandler();

        renderHook(() => usePrefetchMediaItem(undefined));

        await waitFor(() => {
            expect(requestedUrls).toHaveLength(0);
        });
    });
});
