// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, screen, waitFor } from '@testing-library/react';
import { getMockedDatasetStatistics } from 'mocks/mock-dataset-item';
import { getMockedJob } from 'mocks/mock-job';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../api/utils';
import { DATASET_VIEW_ID_PARAM } from '../../../hooks/use-dataset-view-id.hook';
import { server } from '../../../msw-node-setup';
import { ImportDatasetDialogStateProvider } from '../providers/export-import-dataset-dialog-provider.component';
import { ImportExport } from './import-export.component';

const OME_DISABLED_DESCRIPTION =
    'Not available when OME files are present. Export a trained dataset revision from the Models page instead.';

const renderImportExport = (route?: string) => {
    return render(
        <ImportDatasetDialogStateProvider>
            <ImportExport />
        </ImportDatasetDialogStateProvider>,
        route ? { route } : undefined
    );
};

describe('ImportExport', () => {
    beforeEach(() => {
        server.use(
            http.get('/api/projects/{project_id}', () => {
                return HttpResponse.json(getMockedProject({ id: '123' }));
            })
        );
    });

    it('opens the export dialog when export option is selected', async () => {
        let datasetStatisticsRequests = 0;

        server.use(
            http.get('/api/projects/{project_id}/dataset/statistics', () => {
                datasetStatisticsRequests++;
                return HttpResponse.json(getMockedDatasetStatistics());
            }),
            http.get('/api/projects/{project_id}/dataset/items', () => {
                return HttpResponse.json({
                    pagination: {
                        total: 10,
                        offset: 0,
                        limit: 0,
                        count: 0,
                    },
                    items: [],
                });
            })
        );

        renderImportExport();

        await waitFor(() => expect(datasetStatisticsRequests).toBe(1));

        fireEvent.click(await screen.findByRole('button', { name: /import export dataset/i }));
        fireEvent.click(await screen.findByRole('menuitem', { name: 'Export dataset' }));

        expect(screen.getByRole('heading', { name: /Export settings/i })).toBeVisible();

        fireEvent.click(screen.getByRole('radio', { name: 'COCO' }));
        await waitFor(() => expect(datasetStatisticsRequests).toBeGreaterThanOrEqual(1));
    });

    it('exports the selected dataset view when it has no OME files', async () => {
        let exportRequestBody: Record<string, unknown> | undefined;
        const datasetItemsViewIds: (string | null)[] = [];
        const datasetStatisticsViewIds: (string | null)[] = [];

        server.use(
            http.get('/api/projects/{project_id}/dataset/statistics', ({ request }) => {
                datasetStatisticsViewIds.push(new URL(request.url).searchParams.get('dataset_view_id'));

                return HttpResponse.json(getMockedDatasetStatistics());
            }),
            http.get('/api/projects/{project_id}/dataset/views', () => {
                return HttpResponse.json([
                    {
                        id: 'view-1',
                        project_id: '123',
                        name: 'Canada signs',
                        created_at: '2026-01-19T08:15:00.000000+00:00',
                    },
                ]);
            }),
            http.get('/api/projects/{project_id}/dataset/items', ({ request }) => {
                datasetItemsViewIds.push(new URL(request.url).searchParams.get('dataset_view_id'));

                return HttpResponse.json({
                    pagination: { total: 10, offset: 0, limit: 0, count: 0 },
                    items: [],
                });
            }),
            http.post('/api/jobs', async ({ request }) => {
                exportRequestBody = (await request.json()) as Record<string, unknown>;

                return HttpResponse.json(getMockedJob({ job_id: 'job-1' }));
            })
        );

        renderImportExport(`/projects/123?${DATASET_VIEW_ID_PARAM}=view-1`);

        await waitFor(() => expect(datasetStatisticsViewIds).toEqual(['view-1']));

        fireEvent.click(await screen.findByRole('button', { name: /import export dataset/i }));
        fireEvent.click(await screen.findByRole('menuitem', { name: 'Export dataset view' }));

        expect(await screen.findByRole('heading', { name: 'Export dataset view' })).toBeVisible();

        await waitFor(() => expect(datasetItemsViewIds.length).toBeGreaterThan(0));
        expect(datasetItemsViewIds.every((id) => id === 'view-1')).toBe(true);

        fireEvent.click(screen.getByRole('button', { name: 'Export' }));

        await waitFor(() => expect(exportRequestBody).toBeDefined());
        expect(exportRequestBody).toEqual(expect.objectContaining({ dataset_id: null, dataset_view_id: 'view-1' }));
    });

    it.each([
        {
            scope: 'dataset',
            datasetViewId: null,
            route: undefined,
            menuItemName: 'Export dataset',
            dialogHeading: /Export settings/i,
        },
        {
            scope: 'selected dataset view',
            datasetViewId: 'view-ome',
            route: `/projects/123?${DATASET_VIEW_ID_PARAM}=view-ome`,
            menuItemName: 'Export dataset view',
            dialogHeading: /Export dataset view/i,
        },
    ])(
        'disables export with guidance to the Models page when the $scope contains OME files',
        async ({ datasetViewId, route, menuItemName, dialogHeading }) => {
            const datasetStatisticsViewIds: (string | null)[] = [];

            server.use(
                http.get('/api/projects/{project_id}/dataset/views', () => {
                    return HttpResponse.json([
                        {
                            id: 'view-ome',
                            project_id: '123',
                            name: 'OME view',
                            created_at: '2026-01-19T08:15:00.000000+00:00',
                        },
                    ]);
                }),
                http.get('/api/projects/{project_id}/dataset/statistics', ({ request }) => {
                    datasetStatisticsViewIds.push(new URL(request.url).searchParams.get('dataset_view_id'));

                    return HttpResponse.json(
                        getMockedDatasetStatistics({
                            media_counts: { images: 2, videos: 0, video_frames: 0, ome_images: 1, ome_planes: 4 },
                        })
                    );
                })
            );

            renderImportExport(route);

            fireEvent.click(await screen.findByRole('button', { name: /import export dataset/i }));

            expect(await screen.findByText(OME_DISABLED_DESCRIPTION)).toBeVisible();
            expect(datasetStatisticsViewIds).toEqual([datasetViewId]);

            const exportMenuItem = screen.getByRole('menuitem', { name: menuItemName });
            expect(exportMenuItem).toHaveAttribute('aria-disabled', 'true');
            expect(exportMenuItem).toHaveAccessibleDescription(OME_DISABLED_DESCRIPTION);
            expect(screen.getByRole('menuitem', { name: 'Import dataset' })).not.toHaveAttribute(
                'aria-disabled',
                'true'
            );

            fireEvent.click(exportMenuItem);
            expect(screen.queryByRole('heading', { name: dialogHeading })).not.toBeInTheDocument();
        }
    );

    it('keeps export disabled without the OME description while statistics are loading', async () => {
        let resolveStatistics!: () => void;
        const statisticsLoaded = new Promise<void>((resolve) => {
            resolveStatistics = resolve;
        });

        server.use(
            http.get('/api/projects/{project_id}/dataset/statistics', async () => {
                await statisticsLoaded;
                return HttpResponse.json(getMockedDatasetStatistics());
            })
        );

        renderImportExport();

        fireEvent.click(await screen.findByRole('button', { name: /import export dataset/i }));

        const exportMenuItem = await screen.findByRole('menuitem', { name: 'Export dataset' });
        expect(exportMenuItem).toHaveAttribute('aria-disabled', 'true');
        expect(screen.queryByText(OME_DISABLED_DESCRIPTION)).not.toBeInTheDocument();

        resolveStatistics();

        await waitFor(() => expect(exportMenuItem).not.toHaveAttribute('aria-disabled', 'true'));
    });

    it('keeps export disabled without the OME description when statistics fail to load', async () => {
        let statisticsRequests = 0;

        server.use(
            http.get('/api/projects/{project_id}/dataset/statistics', () => {
                statisticsRequests++;
                return new HttpResponse(null, { status: 500 });
            })
        );

        renderImportExport();

        await waitFor(() => expect(statisticsRequests).toBe(1));

        fireEvent.click(await screen.findByRole('button', { name: /import export dataset/i }));

        const exportMenuItem = await screen.findByRole('menuitem', { name: 'Export dataset' });
        expect(exportMenuItem).toHaveAttribute('aria-disabled', 'true');
        expect(screen.queryByText(OME_DISABLED_DESCRIPTION)).not.toBeInTheDocument();
        expect(screen.getByRole('menuitem', { name: 'Import dataset' })).not.toHaveAttribute('aria-disabled', 'true');
    });
});
