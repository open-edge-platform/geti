// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React from 'react';

import type { DatasetStatisticsView } from '@/api/types';
import { screen, within } from '@testing-library/react';
import { getMockedDatasetStatistics } from 'mocks/mock-dataset-item';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';
import * as actualRecharts from 'recharts' with { rstest: 'importActual' };
import { render } from 'test-utils/render';

import { http } from '../../../../../api/utils';
import { server } from '../../../../../msw-node-setup';
import { DatasetStatisticsContent } from './dataset-statistics-content.component';

rs.mock('recharts', () => ({
    ...actualRecharts,
    ResponsiveContainer: ({ children }: { children: React.ReactElement }) =>
        React.cloneElement(children, { width: 800, height: 200 } as React.HTMLAttributes<unknown>),
}));

const renderStatistics = (statistics: Partial<DatasetStatisticsView> = {}) => {
    server.use(
        http.get('/api/projects/{project_id}', () => HttpResponse.json(getMockedProject())),
        http.get('/api/projects/{project_id}/dataset/statistics', () =>
            HttpResponse.json(getMockedDatasetStatistics(statistics))
        )
    );

    return render(<DatasetStatisticsContent />);
};

describe('DatasetStatisticsContent', () => {
    it('omits OME counts and card when the dataset has no OME images', async () => {
        renderStatistics({
            media_counts: { images: 10, videos: 2, video_frames: 20, ome_images: 0, ome_planes: 0 },
            annotations_counts: {
                annotated_images: 5,
                annotated_videos: 1,
                annotated_video_frames: 3,
                annotated_ome_images: 0,
                annotated_ome_planes: 0,
                instances: 6,
                instances_per_label: [],
            },
        });

        const mediaCard = await screen.findByRole('group', { name: 'Number of media' });
        expect(within(mediaCard).getByText('10')).toBeVisible();
        expect(within(mediaCard).getByText('2')).toBeVisible();
        expect(within(mediaCard).queryByText('OME')).not.toBeInTheDocument();
        expect(screen.queryByRole('group', { name: 'Annotated OME / planes' })).not.toBeInTheDocument();
    });

    it('shows OME media count and annotated OME / planes card when the dataset has OME images', async () => {
        renderStatistics({
            media_counts: { images: 4, videos: 1, video_frames: 10, ome_images: 3, ome_planes: 24 },
            annotations_counts: {
                annotated_images: 2,
                annotated_videos: 1,
                annotated_video_frames: 5,
                annotated_ome_images: 2,
                annotated_ome_planes: 9,
                instances: 12,
                instances_per_label: [],
            },
        });

        const mediaCard = await screen.findByRole('group', { name: 'Number of media' });
        expect(within(mediaCard).getByText('OME')).toBeVisible();
        expect(within(mediaCard).getByText('3')).toBeVisible();

        const omeCard = screen.getByRole('group', { name: 'Annotated OME / planes' });
        expect(within(omeCard).getByText('OME:')).toBeVisible();
        expect(within(omeCard).getByText('2')).toBeVisible();
        expect(within(omeCard).getByText('Planes:')).toBeVisible();
        expect(within(omeCard).getByText('9')).toBeVisible();
    });
});
