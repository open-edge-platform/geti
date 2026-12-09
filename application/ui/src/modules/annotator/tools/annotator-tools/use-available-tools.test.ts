// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { getMockedMediaImage, getMockedOmePlane } from 'mocks/mock-media';
import { renderHook } from 'test-utils/render';

import { useProjectTask } from '../../../../hooks/use-project-task.hook';
import { useSelectedMediaItem } from '../../selected-media-item-provider.component';
import { useAvailableTools } from './use-available-tools';

rs.mock('../../../../hooks/use-project-task.hook', () => ({
    useProjectTask: rs.fn(() => 'instance_segmentation'),
}));

rs.mock('../../selected-media-item-provider.component', () => ({
    useSelectedMediaItem: rs.fn(),
}));

describe('useAvailableTools', () => {
    beforeEach(() => {
        rs.mocked(useProjectTask).mockReturnValue('instance_segmentation');
    });

    it('keeps smart tools enabled for a standard image within canvas limits', () => {
        rs.mocked(useSelectedMediaItem).mockReturnValue({
            mediaItem: getMockedMediaImage({ width: 1024, height: 768 }),
        } as ReturnType<typeof useSelectedMediaItem>);

        const { result } = renderHook(() => useAvailableTools());

        expect(result.current.map(({ type }) => type)).toContain('sam');
        expect(result.current.map(({ type }) => type)).toContain('magnetic-lasso');
        expect(result.current.map(({ type }) => type)).toContain('ssim');
    });

    it('disables magnetic lasso for an OME plane (even pyramidal slides) while keeping SAM, SSIM, and manual tools', () => {
        rs.mocked(useSelectedMediaItem).mockReturnValue({
            mediaItem: getMockedOmePlane({ width: 20000, height: 20000 }),
        } as ReturnType<typeof useSelectedMediaItem>);

        const { result } = renderHook(() => useAvailableTools());

        expect(result.current.map(({ type }) => type)).toEqual(['selection', 'polygon', 'sam', 'ssim']);
    });

    it('disables all smart tools for an oversized standard image', () => {
        rs.mocked(useSelectedMediaItem).mockReturnValue({
            mediaItem: getMockedMediaImage({ width: 20000, height: 20000 }),
        } as ReturnType<typeof useSelectedMediaItem>);

        const { result } = renderHook(() => useAvailableTools());

        expect(result.current.map(({ type }) => type)).toEqual(['selection', 'polygon']);
    });
});
