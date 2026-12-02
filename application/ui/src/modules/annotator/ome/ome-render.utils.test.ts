// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { getMockedOmeImageMetadata } from 'mocks/mock-ome';

import { OME_PREVIEW_MAX_SIZE, OME_SETTLED_MAX_SIZE, selectOmeRenderTarget } from './ome-render.utils';

describe('selectOmeRenderTarget', () => {
    it('uses native level 0 without max_size for small single-level images', () => {
        const metadata = getMockedOmeImageMetadata({
            size_x: 1024,
            size_y: 768,
            pyramid_levels: [{ level: 0, width: 1024, height: 768 }],
        });

        expect(selectOmeRenderTarget(metadata, 'settled')).toEqual({ level: 0 });
        expect(selectOmeRenderTarget(metadata, 'preview')).toEqual({ level: 0 });
    });

    it('downsamples large non-pyramidal images to stay inside the backend render memory budget', () => {
        const metadata = getMockedOmeImageMetadata({
            size_x: 8000,
            size_y: 6000,
            pyramid_levels: [],
        });

        expect(selectOmeRenderTarget(metadata, 'settled')).toEqual({ level: 0, maxSize: OME_SETTLED_MAX_SIZE });
        expect(selectOmeRenderTarget(metadata, 'preview')).toEqual({ level: 0, maxSize: OME_PREVIEW_MAX_SIZE });
    });

    it('picks the coarsest native pyramid level near target resolution on pyramidal slides', () => {
        const metadata = getMockedOmeImageMetadata({
            size_x: 40000,
            size_y: 30000,
            pyramid_levels: [
                { level: 0, width: 40000, height: 30000 },
                { level: 1, width: 20000, height: 15000 },
                { level: 2, width: 10000, height: 7500 },
                { level: 3, width: 5000, height: 3750 },
                { level: 4, width: 2500, height: 1875 },
                { level: 5, width: 1250, height: 937 },
            ],
        });

        expect(selectOmeRenderTarget(metadata, 'settled')).toEqual({ level: 4 });
        expect(selectOmeRenderTarget(metadata, 'preview')).toEqual({ level: 5 });
    });

    it('caps a sparse pyramid level with max_size when it is still far above target size', () => {
        const metadata = getMockedOmeImageMetadata({
            size_x: 16000,
            size_y: 12000,
            pyramid_levels: [
                { level: 0, width: 16000, height: 12000 },
                { level: 1, width: 800, height: 600 },
            ],
        });

        expect(selectOmeRenderTarget(metadata, 'settled')).toEqual({ level: 0, maxSize: OME_SETTLED_MAX_SIZE });
        expect(selectOmeRenderTarget(metadata, 'preview')).toEqual({ level: 0, maxSize: OME_PREVIEW_MAX_SIZE });
    });
});
