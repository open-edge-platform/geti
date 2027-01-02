// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { RoboflowUniverseSource } from '@/api/types';
import { isNil } from 'lodash-es';

export type ProviderStaging = {
    jobId: string;
    source: RoboflowUniverseSource;
    preparationFailed?: boolean;
};

export type DatasetImportState<T> = {
    size: number;
    fileName: string;
    importJobId: string | null;
    prepareJobId: string | null;
    stagedDatasetId: string;
    step: T;
    staging?: ProviderStaging;
};

export const getParsedLocalStorage = <T>(key: string): T | null => {
    const item = localStorage.getItem(key);

    if (isNil(item)) {
        return null;
    }

    try {
        return JSON.parse(item) as T;
    } catch {
        localStorage.removeItem(key);
        return null;
    }
};
