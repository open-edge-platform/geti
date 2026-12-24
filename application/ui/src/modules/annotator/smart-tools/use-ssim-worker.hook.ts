// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { i18n } from '@/i18n';
import { useQuery } from '@tanstack/react-query';
import { Remote, wrap } from 'comlink';

import { executeWithTimeout } from './execute-with-timeout';
import type { SSIMWorkerApi, SSIMWorkerInstance } from './webworkers/ssim-worker.interface';
import { createWorkerErrorMonitor } from './worker-error-monitor';

// Separate OpenCV download (stall-bounded) from WASM compilation (total-time bounded) so a slow
// remote connection sharing HTTP/2 bandwidth with SAM assets does not trip the build timeout.
const SSIM_ASSET_DOWNLOAD_STALL_TIMEOUT_MS = 30_000;
const SSIM_WORKER_BUILD_TIMEOUT_MS = 30_000;
export const SSIM_WORKER_QUERY_KEY = ['workers', 'SSIM'];

export const useSSIMWorker = (enabled = true) => {
    const { data, isLoading, isError, error } = useQuery<{ worker: Worker; instance: Remote<SSIMWorkerInstance> }>({
        queryKey: SSIM_WORKER_QUERY_KEY,
        queryFn: async ({ signal }) => {
            const worker = new Worker(new URL('./webworkers/ssim-worker', import.meta.url), {
                type: 'module',
            });
            // Wrap in an arrow so `terminate` is called as a method on `worker` (this === worker);
            // passing `worker.terminate` directly would invoke it with `this === signal` → "Illegal invocation".
            signal.addEventListener('abort', () => worker.terminate(), { once: true });

            const workerMonitor = createWorkerErrorMonitor(worker, 'SSIM');

            try {
                const ssimWorker = wrap<SSIMWorkerApi>(worker);
                const workerBuildOperation = i18n.t('annotator.tools.ssim.operations.workerBuild');

                // Bound worker script boot separately from the streaming OpenCV download;
                // otherwise a load failure or hang before `expose()` leaves Comlink pending forever.
                await executeWithTimeout(
                    workerMonitor.race(ssimWorker.ping()),
                    workerBuildOperation,
                    SSIM_WORKER_BUILD_TIMEOUT_MS
                );

                await workerMonitor.race(ssimWorker.prefetchAssets(SSIM_ASSET_DOWNLOAD_STALL_TIMEOUT_MS));

                const instance = await executeWithTimeout(
                    workerMonitor.race(ssimWorker.build()),
                    workerBuildOperation,
                    SSIM_WORKER_BUILD_TIMEOUT_MS
                );

                if (signal.aborted) {
                    throw signal.reason;
                }

                return { worker, instance };
            } catch (buildError) {
                worker.terminate();

                throw buildError;
            } finally {
                workerMonitor.cleanup();
            }
        },
        staleTime: Infinity,
        // The worker is project-agnostic and lives for the whole page; evicting the entry would leak
        // it, since tanstack doesn't abort on gc.
        gcTime: Infinity,
        retry: 2,
        enabled,
    });

    return { worker: data?.instance, rawWorker: data?.worker, isLoading, isError, error };
};
