// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { buildSSIMInstance } from '@geti-ui/smart-tools';
import { expose, proxy } from 'comlink';

import { clearPrefetchedAssets, downloadWithStallTimeout, setPrefetchedAsset, toAbsoluteUrl } from './asset-prefetch';
import { OPENCV_SOURCE_PATH } from './opencv-source';
import type { SSIMWorkerApi } from './ssim-worker.interface';

const OPENCV_URL = toAbsoluteUrl(OPENCV_SOURCE_PATH);

const WorkerApi: SSIMWorkerApi = {
    ping: () => true,
    prefetchAssets: async (stallTimeoutMs) => {
        setPrefetchedAsset(OPENCV_URL, await downloadWithStallTimeout(OPENCV_URL, stallTimeoutMs));
    },
    build: async () => {
        try {
            const instance = await buildSSIMInstance();

            return proxy(instance);
        } finally {
            clearPrefetchedAssets();
        }
    },
};

expose(WorkerApi);
