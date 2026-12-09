// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { screen } from '@testing-library/react';
import { getMockedPipeline } from 'mocks/mock-pipeline';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from './api/utils';
import { paths } from './constants/paths';
import { Layout } from './layout';
import { server } from './msw-node-setup';

describe('Layout', () => {
    beforeEach(() => {
        const project = getMockedProject({ id: 'project-1', name: 'Test Project' });

        server.use(
            http.get('/api/projects', () => HttpResponse.json([project])),
            http.get('/api/projects/{project_id}', () => HttpResponse.json(project)),
            http.get('/api/projects/{project_id}/pipeline', () => HttpResponse.json(getMockedPipeline())),
            http.get('/api/system/devices/inference', () => HttpResponse.json([])),
            http.get('/api/sources', () => HttpResponse.json([])),
            http.get('/api/sinks', () => HttpResponse.json([])),
            http.get('/api/jobs', () => HttpResponse.json([]))
        );
    });

    it.each([
        {
            description: 'dataset route',
            route: paths.project.dataset.index({ projectId: 'project-1' }),
            path: paths.project.dataset.index.pattern,
            expectedTab: 'Dataset',
        },
        {
            description: 'dataset item route',
            route: paths.project.dataset.item.index({ projectId: 'project-1', datasetItemId: 'item-1' }),
            path: paths.project.dataset.item.index.pattern,
            expectedTab: 'Dataset',
        },
        {
            description: 'dataset video frame route',
            route: paths.project.dataset.item.frame({
                projectId: 'project-1',
                datasetItemId: 'video-1',
                frameNumber: '42',
            }),
            path: paths.project.dataset.item.frame.pattern,
            expectedTab: 'Dataset',
        },
        {
            description: 'models route',
            route: paths.project.models({ projectId: 'project-1' }),
            path: paths.project.models.pattern,
            expectedTab: 'Models',
        },
        {
            description: 'inference route',
            route: paths.project.inference({ projectId: 'project-1' }),
            path: paths.project.inference.pattern,
            expectedTab: 'Inference',
        },
    ])('selects the $expectedTab tab on the $description', async ({ route, path, expectedTab }) => {
        render(<Layout />, { route, path });

        const activeTab = await screen.findByRole('tab', { name: expectedTab });

        expect(activeTab).toHaveAttribute('aria-selected', 'true');
    });
});
