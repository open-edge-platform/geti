// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { SSIM } from '@geti-ui/smart-tools';
import type { ProxyMarked } from 'comlink';

export type SSIMWorkerInstance = SSIM & ProxyMarked;

export type SSIMWorkerApi = {
    ping: () => true;
    prefetchAssets: (stallTimeoutMs: number) => Promise<void>;
    build: () => Promise<SSIMWorkerInstance>;
};
