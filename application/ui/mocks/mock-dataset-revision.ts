// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { AnnotationDTO, DatasetRevision } from '@/api/types';
import { delay, HttpResponse } from 'msw';

import { http } from '../src/api/utils';

export const getMockedDatasetRevision = (overrides: Partial<DatasetRevision> = {}): DatasetRevision => ({
    id: 'dataset-1',
    created_at: '2025-01-01T00:00:00.000000+00:00',
    name: 'Dataset Revision 1',
    item_counts: {
        training: 70,
        validation: 20,
        testing: 10,
        total: 100,
    },
    files_deleted: false,
    size: 1048576,
    ...overrides,
});

export const mockRevisionAnnotations = (shape: AnnotationDTO['shape'], delayMs = 0) =>
    http.get(
        '/api/projects/{project_id}/dataset_revisions/{dataset_revision_id}/items/{dataset_item_id}/annotations',
        async () => {
            await delay(delayMs);
            const label = { id: 'saved-label', name: 'Training label', color: '#2424a0' };

            return HttpResponse.json({ labels: [label], annotations: [{ shape, labels: [{ id: label.id }] }] });
        }
    );
