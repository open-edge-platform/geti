// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { TaskType } from '@/api/types';
import { act, renderHook } from '@testing-library/react';
import { getMockedProject } from 'mocks/mock-project';

import { useUploadFiles } from './use-upload-files';

const taskType: { current: TaskType } = { current: 'classification' };
const uploadMediaMock = rs.fn();

rs.mock('hooks/api/project.hook', () => ({
    useProject: () => ({
        data: getMockedProject({ task: { ...getMockedProject().task, task_type: taskType.current } }),
    }),
}));

rs.mock('../api/use-media-upload', () => ({
    useMediaUpload: () => ({ uploadMedia: uploadMediaMock }),
}));

rs.mock('../providers/media-upload-context', () => ({
    useIsUploading: () => false,
}));

const getFile = (name: string) => new File([''], name);

const upload = async (names: string[]) => {
    const { result } = renderHook(() => useUploadFiles());
    const files = names.map(getFile);

    await act(() => result.current.uploadFiles(files));

    return { result, files };
};

describe('useUploadFiles', () => {
    beforeEach(() => {
        taskType.current = 'classification';
        uploadMediaMock.mockReset();
    });

    it.each([
        ['videos', ['clip.mp4', 'clip.mov']],
        ['OME TIFF images', ['scan.ome.tiff', 'scan.ome.tif']],
        ['OME ZIP archives', ['scan.ome.zip']],
        ['videos and OME images', ['clip.mp4', 'scan.ome.tiff', 'scan.OME.ZIP']],
    ])('uploads %s in a classification project without assigning labels', async (_name, names) => {
        const { result, files } = await upload(names);

        expect(uploadMediaMock).toHaveBeenCalledWith(files);
        expect(result.current.filesForLabelAssignment).toEqual([]);
    });

    it.each([
        ['regular images', ['photo.png', 'photo.jpg']],
        ['regular images and OME images', ['photo.png', 'scan.ome.tiff']],
        ['regular images and videos', ['photo.png', 'clip.mp4']],
        ['plain TIFF images', ['scan.tiff']],
    ])('asks for labels before uploading %s in a classification project', async (_name, names) => {
        const { result, files } = await upload(names);

        expect(uploadMediaMock).not.toHaveBeenCalled();
        expect(result.current.filesForLabelAssignment).toEqual(files);
    });

    it('uploads regular images straight away in a non-classification project', async () => {
        taskType.current = 'detection';

        const { result, files } = await upload(['photo.png']);

        expect(uploadMediaMock).toHaveBeenCalledWith(files);
        expect(result.current.filesForLabelAssignment).toEqual([]);
    });

    it('ignores an empty selection', async () => {
        const { result } = await upload([]);

        expect(uploadMediaMock).not.toHaveBeenCalled();
        expect(result.current.filesForLabelAssignment).toEqual([]);
    });
});
