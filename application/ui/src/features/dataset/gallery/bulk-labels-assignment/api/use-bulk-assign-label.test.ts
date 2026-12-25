// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import * as toastModule from '@/components/toast/toast.component';
import { act, waitFor } from '@testing-library/react';
import { HttpResponse } from 'msw';
import { renderHook } from 'test-utils/render';

import { http } from '../../../../../api/utils';
import { server } from '../../../../../msw-node-setup';
import { createQueryClient, getQueryKey } from '../../../../../query-client/query-client';
import { useBulkAssignLabel } from './use-bulk-assign-label';

describe('useBulkAssignLabel', () => {
    it('skips notifications and query invalidation when there are no images to label', async () => {
        const queryClient = createQueryClient();
        const invalidateQueries = rs.spyOn(queryClient, 'invalidateQueries');
        const toast = rs.spyOn(toastModule, 'toast');
        const { result } = renderHook(() => useBulkAssignLabel(), { queryClient });

        await act(() => result.current.mutate([], ['label-1']));

        expect(toast).not.toHaveBeenCalled();
        expect(invalidateQueries).not.toHaveBeenCalled();
    });

    it('invalidates cached annotations and annotation statistics for assigned media', async () => {
        const queryClient = createQueryClient();
        const annotationsQueryKey = getQueryKey([
            'get',
            '/api/projects/{project_id}/dataset/media/{media_id}/annotations',
            { params: { path: { project_id: '123', media_id: 'media-1' } } },
        ]);
        const statisticsQueryKey = getQueryKey([
            'get',
            '/api/projects/{project_id}/dataset/media/{media_id}/annotations/statistics',
            { params: { path: { project_id: '123', media_id: 'media-1' } } },
        ]);
        const datasetStatisticsQueryKey = getQueryKey([
            'get',
            '/api/projects/{project_id}/dataset/statistics',
            { params: { path: { project_id: '123' }, query: { dataset_view_id: null } } },
        ]);
        queryClient.setQueryData(annotationsQueryKey, { annotations: [], user_reviewed: false, subset: 'unassigned' });
        queryClient.setQueryData(statisticsQueryKey, { annotation_count: 0, unique_label_count: 0 });
        queryClient.setQueryData(datasetStatisticsQueryKey, { media_counts: {}, annotations_counts: {} });

        server.use(
            http.post('/api/projects/{project_id}/dataset/media/{media_id}/annotations', () =>
                HttpResponse.json({ annotations: [], user_reviewed: true, subset: 'unassigned' })
            )
        );

        const { result } = renderHook(() => useBulkAssignLabel(), { queryClient });

        await act(async () => {
            await result.current.mutate(['media-1'], ['label-1']);
        });

        expect(queryClient.getQueryState(annotationsQueryKey)?.isInvalidated).toBe(true);
        expect(queryClient.getQueryState(statisticsQueryKey)?.isInvalidated).toBe(true);
        expect(queryClient.getQueryState(datasetStatisticsQueryKey)?.isInvalidated).toBe(true);
    });

    it('keeps the number of concurrent requests bounded for a large selection', async () => {
        const mediaIds = Array.from({ length: 100 }, (_, index) => `media-${index}`);

        let inFlight = 0;
        let maxInFlight = 0;
        let totalRequests = 0;

        server.use(
            http.post('/api/projects/{project_id}/dataset/media/{media_id}/annotations', async () => {
                inFlight += 1;
                totalRequests += 1;
                maxInFlight = Math.max(maxInFlight, inFlight);

                await new Promise((resolve) => setTimeout(resolve, 0));

                inFlight -= 1;

                return HttpResponse.json({ annotations: [], user_reviewed: false, subset: 'unassigned' });
            })
        );

        const { result } = renderHook(() => useBulkAssignLabel());

        await act(async () => {
            await result.current.mutate(mediaIds, ['label-1']);
        });

        await waitFor(() => {
            expect(totalRequests).toBe(mediaIds.length);
        });

        expect(maxInFlight).toBe(10);
    });
});
