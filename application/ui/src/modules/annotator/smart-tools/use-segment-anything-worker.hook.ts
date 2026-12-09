// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { i18n } from '@/i18n';
import { queryOptions, useQuery, useQueryClient } from '@tanstack/react-query';
import { Remote, wrap } from 'comlink';

import { executeWithTimeout } from './execute-with-timeout';
import {
    SAM_ASSET_DOWNLOAD_STALL_TIMEOUT_MS,
    SAM_WORKER_BUILD_TIMEOUT_MS,
    SAM_WORKER_INIT_TIMEOUT_MS,
} from './sam-timeouts';
import type {
    SegmentAnythingWorkerApi,
    SegmentAnythingWorkerInstance,
} from './webworkers/segment-anything.worker.interface';

export type SegmentAnythingRemoteInstance = Remote<SegmentAnythingWorkerInstance>;

const createWorkerErrorMonitor = (worker: Worker) => {
    let rejectOnError: (error: Error) => void = () => undefined;
    const onWorkerError = new Promise<never>((_, reject) => {
        rejectOnError = reject;
    });
    // Avoid unhandled rejections if an error event arrives when no promise is racing it.
    onWorkerError.catch(() => undefined);

    const handleError = (event: ErrorEvent) => {
        rejectOnError(new Error(event.message || 'SAM worker failed to start'));
    };
    const handleMessageError = () => {
        rejectOnError(new Error('SAM worker failed to deserialize a message'));
    };

    worker.addEventListener('error', handleError);
    worker.addEventListener('messageerror', handleMessageError);

    return {
        race: <T>(promise: Promise<T>) => Promise.race([promise, onWorkerError]),
        cleanup: () => {
            worker.removeEventListener('error', handleError);
            worker.removeEventListener('messageerror', handleMessageError);
        },
    };
};

// `gcTime: Infinity` is critical: the default 5-min gc would evict the worker
// entry whenever SAM is unmounted (switching tools/projects), causing the
// next mount to spawn a brand-new worker that re-downloads the ORT wasm +
// JSEP `.mjs` glue + the multi-MB SAM `.onnx` models. It would also leak the
// previous worker, since tanstack doesn't fire the abort signal on gc — only
// on cancellation of an in-flight query. Keeping the entry alive for the
// lifetime of the page reuses the same worker (and its resident sessions)
// across every mount.
const segmentAnythingWorkerQueryOptions = (enabled = true) =>
    queryOptions<{ worker: Worker; instance: SegmentAnythingRemoteInstance }>({
        queryKey: ['workers', 'SEGMENT_ANYTHING'],
        queryFn: async ({ signal }) => {
            const worker = new Worker(new URL('./webworkers/segment-anything.worker', import.meta.url), {
                type: 'module',
            });
            // Terminate the worker if the query is cancelled (e.g. annotator unmounts)
            // before build/init resolve, so we don't leak the in-flight worker.
            //
            // CRITICAL: pass an arrow function, NOT `worker.terminate` directly.
            // addEventListener invokes the listener with `this = signal`, and
            // `Worker.prototype.terminate` requires `this` to be a Worker — it
            // throws "Illegal invocation" silently and the worker is never
            // killed. With React StrictMode double-mounting effects (or any
            // transient cancellation), every cycle leaked a fresh worker, each
            // of which independently re-fetched opencv (~1MB), the ort bundle,
            // ort wasm, and the SAM `.onnx` models. That was the dominant
            // source of the "ort/opencv fetched 6 times" symptom.
            signal.addEventListener('abort', () => worker.terminate(), { once: true });

            const workerMonitor = createWorkerErrorMonitor(worker);

            try {
                const samWorker = wrap<SegmentAnythingWorkerApi>(worker);

                // Bound worker script boot separately from the unbounded streaming download;
                // otherwise a load failure or hang before `expose()` leaves Comlink pending forever.
                await executeWithTimeout(
                    workerMonitor.race(samWorker.ping()),
                    i18n.t('annotator.tools.autoSegmentation.operations.workerBuild'),
                    SAM_WORKER_BUILD_TIMEOUT_MS
                );

                await workerMonitor.race(samWorker.prefetchAssets(SAM_ASSET_DOWNLOAD_STALL_TIMEOUT_MS));

                const instance = await executeWithTimeout(
                    workerMonitor.race(samWorker.build()),
                    i18n.t('annotator.tools.autoSegmentation.operations.workerBuild'),
                    SAM_WORKER_BUILD_TIMEOUT_MS
                );

                // Only the decoder runs locally; image embeddings come from the backend.
                await executeWithTimeout(
                    workerMonitor.race(instance.init('SEGMENT_ANYTHING_DECODER')),
                    i18n.t('annotator.tools.autoSegmentation.operations.workerInit'),
                    SAM_WORKER_INIT_TIMEOUT_MS
                );

                await workerMonitor.race(samWorker.releaseAssets());

                if (signal.aborted) {
                    throw signal.reason;
                }

                return { worker, instance };
            } catch (error) {
                worker.terminate();

                throw error;
            } finally {
                workerMonitor.cleanup();
            }
        },
        staleTime: Infinity,
        gcTime: Infinity,
        retry: 2,
        enabled,
    });

export const useSegmentAnythingWorker = (enabled = true) => {
    return useQuery({
        ...segmentAnythingWorkerQueryOptions(enabled),
        select: (data) => data.instance,
    });
};

export const useRestartSegmentAnythingWorker = () => {
    const queryClient = useQueryClient();

    return (stuckInstance: SegmentAnythingRemoteInstance) => {
        const { queryKey } = segmentAnythingWorkerQueryOptions();
        const current = queryClient.getQueryData(queryKey);

        if (current?.instance !== stuckInstance) {
            return;
        }

        current.worker.terminate();
        void queryClient.resetQueries({ queryKey, exact: true });
    };
};
