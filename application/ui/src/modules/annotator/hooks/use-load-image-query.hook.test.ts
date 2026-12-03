// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { QueryFunctionContext } from '@tanstack/react-query';
import { getMockedMediaImage, getMockedOmeImage, getMockedOmePlane } from 'mocks/mock-media';

import { loadImageQueryOptions } from './use-load-image-query.hook';

describe('loadImageQueryOptions', () => {
    it.each([
        { name: 'oversized image', media: getMockedMediaImage({ width: 20000, height: 15000 }) },
        { name: 'OME image', media: getMockedOmeImage({ width: 1024, height: 768 }) },
        { name: 'OME plane', media: getMockedOmePlane({ width: 1024, height: 768, z_index: 2, t_index: 1 }) },
    ])('returns a placeholder for $name without downloading it', async ({ media }) => {
        const fetchSpy = rs.spyOn(globalThis, 'fetch');
        const { queryFn, queryKey } = loadImageQueryOptions('p1', media);

        const imageData = await queryFn?.({ queryKey, signal: new AbortController().signal } as QueryFunctionContext<
            typeof queryKey
        >);

        expect(imageData?.width).toBe(1);
        expect(imageData?.height).toBe(1);
        expect(fetchSpy).not.toHaveBeenCalled();
        fetchSpy.mockRestore();
    });
});
