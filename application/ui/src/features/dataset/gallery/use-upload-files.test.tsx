// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { TaskType } from '@/api/types';
import { act, waitFor } from '@testing-library/react';
import { getMockedMediaImage } from 'mocks/mock-media';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';
import { renderHook } from 'test-utils/render';

import * as actualTusUpload from '../../../api/tus-upload' with { rstest: 'importActual' };
import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { MediaUploadProvider } from '../providers/media-upload-provider.component';
import { useUploadFiles } from './use-upload-files';

// `tus-js-client` resolves its Node build under Rstest/jsdom, which rejects browser `File` objects.
rs.mock('../../../api/tus-upload', () => ({
    ...actualTusUpload,
    transferFile: async (file: File) => file.name,
}));

const getFile = (name: string) => new File(['data'], name);

const renderUploadFiles = async (taskType: TaskType = 'classification') => {
    const uploadedIds: string[] = [];

    server.use(
        http.get('/api/projects/{project_id}', () =>
            HttpResponse.json(getMockedProject({ task: { ...getMockedProject().task, task_type: taskType } }))
        ),
        http.post('/api/projects/{project_id}/dataset/media:from-upload', async ({ request }) => {
            const { upload_id } = await request.json();
            uploadedIds.push(upload_id);

            return HttpResponse.json(getMockedMediaImage({ id: crypto.randomUUID() }), { status: 201 });
        })
    );

    const { result } = renderHook(() => useUploadFiles(), { wrapper: MediaUploadProvider });

    await waitFor(() => expect(result.current).not.toBeNull());

    return { result, uploadedIds };
};

describe('useUploadFiles', () => {
    it.each([
        ['videos', ['clip.mp4', 'clip.mov']],
        ['OME TIFF images', ['scan.ome.tiff', 'scan.ome.tif']],
        ['OME ZIP archives', ['scan.ome.zip']],
        ['plain ZIP archives', ['scan.zip']],
        ['Zarr ZIP archives', ['scan.zarr.zip']],
        ['OME Zarr ZIP archives', ['scan.OME.ZARR.ZIP']],
        ['videos and OME images', ['clip.mp4', 'scan.ome.tiff', 'scan.OME.ZIP']],
    ])('uploads %s in a classification project without assigning labels', async (_name, names) => {
        const { result, uploadedIds } = await renderUploadFiles('classification');
        const files = names.map(getFile);

        await act(() => result.current.uploadFiles(files));

        expect(uploadedIds).toEqual(names);
        expect(result.current.filesForLabelAssignment).toEqual([]);
    });

    it.each([
        ['regular images', ['photo.png', 'photo.jpg']],
        ['regular images and OME images', ['photo.png', 'scan.ome.tiff']],
        ['regular images and videos', ['photo.png', 'clip.mp4']],
        ['plain TIFF images', ['scan.tiff']],
    ])('asks for labels before uploading %s in a classification project', async (_name, names) => {
        const { result, uploadedIds } = await renderUploadFiles('classification');
        const files = names.map(getFile);

        await act(() => result.current.uploadFiles(files));

        expect(uploadedIds).toEqual([]);
        expect(result.current.filesForLabelAssignment).toEqual(files);
    });

    it('uploads regular images straight away in a non-classification project', async () => {
        const { result, uploadedIds } = await renderUploadFiles('detection');
        const files = [getFile('photo.png')];

        await act(() => result.current.uploadFiles(files));

        expect(uploadedIds).toEqual(['photo.png']);
        expect(result.current.filesForLabelAssignment).toEqual([]);
    });

    it('ignores an empty selection', async () => {
        const { result, uploadedIds } = await renderUploadFiles('classification');

        await act(() => result.current.uploadFiles([]));

        expect(uploadedIds).toEqual([]);
        expect(result.current.filesForLabelAssignment).toEqual([]);
    });
});
