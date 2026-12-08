// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { QueryFunctionContext } from '@tanstack/react-query';
import { HttpResponse } from 'msw';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { mediaPredictionsQueryOptions } from './use-media-predictions';

describe('mediaPredictionsQueryOptions', () => {
    it('sends plane_range without range for OME prediction requests', async () => {
        let receivedBody: unknown;

        server.use(
            http.post('/api/projects/{project_id}/dataset/media:predict', async ({ request }) => {
                receivedBody = await request.json();

                return HttpResponse.json({
                    predictions: [
                        {
                            media: { id: 'ome-1', z_index: 3, t_index: 1 },
                            prediction: [],
                        },
                    ],
                });
            })
        );

        const options = mediaPredictionsQueryOptions({
            projectId: 'project-123',
            selectedModel: {
                modelId: 'model-1',
                modelVariantId: 'variant-1',
                name: 'Model 1 [FP16]',
                optimalConfidenceThreshold: 0.5,
            },
            mediaId: 'ome-1',
            device: 'cpu',
            confidenceThreshold: 0.5,
            planeRange: { z: { start: 3, end: 3, stride: 1 }, t: { start: 1, end: 1, stride: 1 } },
        });

        const result = await options.queryFn?.({
            queryKey: options.queryKey,
            signal: new AbortController().signal,
        } as QueryFunctionContext<typeof options.queryKey>);

        expect(receivedBody).toEqual({
            model_id: 'model-1',
            model_variant_id: 'variant-1',
            device: 'cpu',
            confidence_threshold: 0.5,
            media: [
                {
                    media_id: 'ome-1',
                    plane_range: { z: { start: 3, end: 3, stride: 1 }, t: { start: 1, end: 1, stride: 1 } },
                },
            ],
        });
        expect(result).toHaveLength(1);
    });
});
