// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { QueryClient } from '@tanstack/react-query';
import { waitFor } from '@testing-library/react';
import { renderHook } from 'test-utils/render';

import { SAM_WORKER_BUILD_TIMEOUT_MS } from './sam-timeouts';
import {
    useRestartSegmentAnythingWorker,
    useSegmentAnythingWorker,
    type SegmentAnythingRemoteInstance,
} from './use-segment-anything-worker.hook';

const wrapMock = rs.fn();

rs.mock('comlink', () => ({
    wrap: (worker: unknown) => wrapMock(worker),
}));

const SEGMENT_ANYTHING_WORKER_QUERY_KEY = ['workers', 'SEGMENT_ANYTHING'];

const mockInstance = () => ({}) as unknown as SegmentAnythingRemoteInstance;

const setupCachedWorker = () => {
    const queryClient = new QueryClient();
    const worker = { terminate: rs.fn() } as unknown as Worker;
    const instance = mockInstance();

    queryClient.setQueryData(SEGMENT_ANYTHING_WORKER_QUERY_KEY, { worker, instance });

    const { result } = renderHook(() => useRestartSegmentAnythingWorker(), { queryClient });

    return { queryClient, worker, instance, restartWorker: result.current };
};

class FakeWorker extends EventTarget {
    terminate = rs.fn();
}

describe('useSegmentAnythingWorker', () => {
    const createdWorkers: FakeWorker[] = [];

    beforeEach(() => {
        createdWorkers.length = 0;
        wrapMock.mockReset();

        class MockWorker extends FakeWorker {
            constructor() {
                super();
                createdWorkers.push(this);
            }
        }

        rs.stubGlobal('Worker', MockWorker);
    });

    afterEach(() => {
        rs.useRealTimers();
        rs.unstubAllGlobals();
    });

    it('verifies worker readiness, prefetches assets, initializes the decoder, and releases buffers', async () => {
        const callOrder: string[] = [];
        const instance = {
            init: rs.fn(async (algorithm: string) => {
                callOrder.push(`init:${algorithm}`);
            }),
        };

        wrapMock.mockReturnValue({
            ping: rs.fn(async () => {
                callOrder.push('ping');

                return true;
            }),
            prefetchAssets: rs.fn(async () => {
                callOrder.push('prefetchAssets');
            }),
            build: rs.fn(async () => {
                callOrder.push('build');

                return instance;
            }),
            releaseAssets: rs.fn(async () => {
                callOrder.push('releaseAssets');
            }),
        });

        const queryClient = new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } });
        const { result } = renderHook(() => useSegmentAnythingWorker(true), { queryClient });

        await waitFor(() => expect(result.current.isSuccess).toBe(true));

        expect(result.current.data).toBe(instance);
        expect(callOrder).toEqual([
            'ping',
            'prefetchAssets',
            'build',
            'init:SEGMENT_ANYTHING_DECODER',
            'releaseAssets',
        ]);
        expect(createdWorkers).toHaveLength(1);
        expect(createdWorkers[0].terminate).not.toHaveBeenCalled();
    });

    it('fails fast and terminates the worker when the worker script emits an error before exposing Comlink', async () => {
        wrapMock.mockImplementation((worker: FakeWorker) => ({
            ping: () =>
                new Promise(() => {
                    queueMicrotask(() => worker.dispatchEvent(new ErrorEvent('error', { message: 'Failed to load' })));
                }),
        }));

        const queryClient = new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } });
        const { result } = renderHook(() => useSegmentAnythingWorker(true), { queryClient });

        await waitFor(() => expect(result.current.isError).toBe(true));

        expect(result.current.error?.message).toBe('Failed to load');
        // Initial attempt + 2 retries = 3 terminated workers.
        expect(createdWorkers).toHaveLength(3);
        expect(createdWorkers.every((worker) => worker.terminate.mock.calls.length === 1)).toBe(true);
    });

    it('times out and terminates an unresponsive worker that never exposes Comlink', async () => {
        rs.useFakeTimers();

        wrapMock.mockReturnValue({
            ping: () => new Promise(() => undefined),
        });

        const queryClient = new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } });
        const { result } = renderHook(() => useSegmentAnythingWorker(true), { queryClient });

        // Advance past the readiness timeout for all 3 attempts (initial + 2 retries).
        for (let attempt = 0; attempt < 3; attempt++) {
            await rs.advanceTimersByTimeAsync(SAM_WORKER_BUILD_TIMEOUT_MS + 1);
        }

        expect(result.current.isError).toBe(true);
        expect(createdWorkers).toHaveLength(3);
        expect(createdWorkers.every((worker) => worker.terminate.mock.calls.length === 1)).toBe(true);
    });
});

describe('useRestartSegmentAnythingWorker', () => {
    it('terminates the stuck worker and drops it from the cache', () => {
        const { queryClient, worker, instance, restartWorker } = setupCachedWorker();

        restartWorker(instance);

        expect(worker.terminate).toHaveBeenCalledTimes(1);
        expect(queryClient.getQueryData(SEGMENT_ANYTHING_WORKER_QUERY_KEY)).toBeUndefined();
    });

    it('leaves the current worker alone when the stuck instance was already replaced', () => {
        const { queryClient, worker, instance, restartWorker } = setupCachedWorker();

        restartWorker(mockInstance());

        expect(worker.terminate).not.toHaveBeenCalled();
        expect(queryClient.getQueryData<{ instance: unknown }>(SEGMENT_ANYTHING_WORKER_QUERY_KEY)?.instance).toBe(
            instance
        );
    });
});
