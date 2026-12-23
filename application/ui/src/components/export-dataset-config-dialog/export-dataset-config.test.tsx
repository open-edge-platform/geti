// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Project } from '@/api/types';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { getMockedJob } from 'mocks/mock-job';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { getMockedDatasetStatistics } from '../../../mocks/mock-dataset-item';
import { getMockedProject } from '../../../mocks/mock-project';
import { http } from '../../api/utils';
import { server } from '../../msw-node-setup';
import { ExportDatasetConfig } from './export-dataset-config.component';

describe('ExportDatasetConfig', () => {
    const mockDialogState = {
        isOpen: true,
        open: rs.fn(),
        close: rs.fn(),
        toggle: rs.fn(),
        setOpen: rs.fn(),
        point: { x: 0, y: 0 },
        setPoint: rs.fn(),
    };

    const VIDEO_WARNING = /Exporting videos is not supported by this dataset format/i;
    const EMPTY_LABEL_WARNING_NO_OBJECT = /does not support empty labels.*"No object"/i;
    const EMPTY_LABEL_WARNING_NO_LABEL = /does not support empty labels.*"No label"/i;
    const COCO_WARNING = /The exported dataset won't include any information about the subset assigned to each media/i;

    const renderApp = (project: Project, { videos = 2, emptyLabelInstances = 3 } = {}) => {
        server.use(
            http.get('/api/projects/{project_id}', () => {
                return HttpResponse.json(project);
            }),
            http.get('/api/projects/{project_id}/dataset/statistics', () => {
                const statistics = getMockedDatasetStatistics();

                return HttpResponse.json({
                    ...statistics,
                    media_counts: { ...statistics.media_counts, videos },
                    annotations_counts: {
                        ...statistics.annotations_counts,
                        instances_per_label: [{ label_id: null, instances: emptyLabelInstances }],
                    },
                });
            }),
            http.get('/api/projects/{project_id}/dataset/items', () => {
                return HttpResponse.json({
                    pagination: { total: 0, offset: 0, limit: 0, count: 0 },
                    items: [],
                });
            })
        );

        render(<ExportDatasetConfig dialogState={mockDialogState} datasetId={null} statistics={undefined} />);
    };

    it('shows GETI, VOC and YOLO export options for single-label classification task', async () => {
        renderApp(
            getMockedProject({
                task: { exclusive_labels: true, task_type: 'classification' },
            })
        );

        expect(await screen.findByText('Export dataset')).toBeVisible();
        expect(screen.getByRole('radio', { name: 'Geti' })).toBeVisible();
        expect(screen.getByRole('radio', { name: 'VOC' })).toBeVisible();
        expect(screen.getByRole('radio', { name: 'YOLO' })).toBeVisible();
        expect(screen.queryByRole('radio', { name: 'COCO' })).not.toBeInTheDocument();
    });

    it('does not show the YOLO export option for multi-label classification task', async () => {
        renderApp(
            getMockedProject({
                task: { exclusive_labels: false, task_type: 'classification' },
            })
        );

        expect(await screen.findByText('Export dataset')).toBeVisible();
        expect(screen.getByRole('radio', { name: 'Geti' })).toBeVisible();
        expect(screen.getByRole('radio', { name: 'VOC' })).toBeVisible();
        expect(screen.queryByRole('radio', { name: 'YOLO' })).not.toBeInTheDocument();
    });

    it('shows GETI, COCO and YOLO export options for instance_segmentation task', async () => {
        renderApp(
            getMockedProject({
                task: { exclusive_labels: true, task_type: 'instance_segmentation' },
            })
        );

        expect(await screen.findByText('Export dataset')).toBeVisible();
        expect(screen.getByRole('radio', { name: 'Geti' })).toBeVisible();
        expect(screen.getByRole('radio', { name: 'COCO' })).toBeVisible();
        expect(screen.getByRole('radio', { name: 'YOLO' })).toBeVisible();
    });

    it('does not show the video export warning when the default Geti format is selected', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'instance_segmentation' } }));

        expect(await screen.findByText('Export dataset')).toBeVisible();
        expect(screen.getByRole('radio', { name: 'Geti' })).toBeChecked();
        expect(screen.queryByText(VIDEO_WARNING)).not.toBeInTheDocument();
    });

    it('shows the video export warning when a non-Geti format is selected', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'instance_segmentation' } }));

        fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
        expect(screen.getByRole('radio', { name: 'COCO' })).toBeChecked();
        expect(await screen.findByText(VIDEO_WARNING)).toBeVisible();

        fireEvent.click(screen.getByRole('radio', { name: 'Geti' }));
        expect(screen.getByRole('radio', { name: 'Geti' })).toBeChecked();
        expect(screen.queryByText(VIDEO_WARNING)).not.toBeInTheDocument();
    });

    it('shows the empty label warning for a task with empty labels when a non-Geti format is selected', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } }));

        fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
        expect(screen.getByRole('radio', { name: 'COCO' })).toBeChecked();
        expect(await screen.findByText(EMPTY_LABEL_WARNING_NO_OBJECT)).toBeVisible();

        fireEvent.click(screen.getByRole('radio', { name: 'Geti' }));
        expect(screen.getByRole('radio', { name: 'Geti' })).toBeChecked();
        expect(screen.queryByText(EMPTY_LABEL_WARNING_NO_OBJECT)).not.toBeInTheDocument();
    });

    it('does not show the empty label warning for a single-label classification task', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'classification' } }));

        fireEvent.click(await screen.findByRole('radio', { name: 'VOC' }));
        expect(screen.getByRole('radio', { name: 'VOC' })).toBeChecked();

        expect(await screen.findByText(VIDEO_WARNING)).toBeVisible();
        expect(screen.queryByText(EMPTY_LABEL_WARNING_NO_OBJECT)).not.toBeInTheDocument();
        expect(screen.queryByText(EMPTY_LABEL_WARNING_NO_LABEL)).not.toBeInTheDocument();
    });

    it('does not show the video warning when the dataset has no videos', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } }), { videos: 0 });

        fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
        expect(await screen.findByText(EMPTY_LABEL_WARNING_NO_OBJECT)).toBeVisible();
        expect(screen.queryByText(VIDEO_WARNING)).not.toBeInTheDocument();
    });

    it('does not show the empty label warning when the dataset has no empty labels', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } }), {
            emptyLabelInstances: 0,
        });

        fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
        expect(await screen.findByText(VIDEO_WARNING)).toBeVisible();
        expect(screen.queryByText(EMPTY_LABEL_WARNING_NO_OBJECT)).not.toBeInTheDocument();
    });

    it('does not show any warning when the dataset has neither videos nor empty labels', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } }), {
            videos: 0,
            emptyLabelInstances: 0,
        });

        fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
        expect(screen.getByRole('radio', { name: 'COCO' })).toBeChecked();

        await expect(screen.findByText(/please use the Geti export format/i)).rejects.toThrow();
    });

    it('shows the COCO subset warning', async () => {
        renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } }), { videos: 0 });

        fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
        expect(await screen.findByText(COCO_WARNING)).toBeVisible();
    });

    describe('dataset views', () => {
        const renderViewApp = () => {
            let exportRequestBody: Record<string, unknown> | undefined;

            server.use(
                http.get('/api/projects/{project_id}', () => {
                    return HttpResponse.json(
                        getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } })
                    );
                }),
                http.post('/api/jobs', async ({ request }) => {
                    exportRequestBody = (await request.json()) as Record<string, unknown>;

                    return HttpResponse.json(getMockedJob({ job_id: 'job-1' }));
                })
            );

            render(
                <ExportDatasetConfig
                    dialogState={mockDialogState}
                    datasetId={null}
                    datasetViewId='view-1'
                    datasetViewName='Canada signs'
                    statistics={undefined}
                />
            );

            return () => exportRequestBody;
        };

        it('shows the name of the dataset view being exported', async () => {
            renderViewApp();

            expect(await screen.findByRole('heading', { name: 'Export dataset view' })).toBeVisible();
            expect(screen.getByText('View: Canada signs')).toBeVisible();
        });

        it('sends the dataset view id when submitting the export job', async () => {
            const getExportRequestBody = renderViewApp();

            fireEvent.click(await screen.findByRole('button', { name: 'Export' }));

            await waitFor(() => expect(getExportRequestBody()).toBeDefined());
            expect(getExportRequestBody()).toEqual(
                expect.objectContaining({ dataset_id: null, dataset_view_id: 'view-1' })
            );
        });

        it('does not show a view row when exporting the entire dataset', async () => {
            renderApp(getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } }));

            expect(await screen.findByText('Export dataset')).toBeVisible();
            expect(screen.queryByText(/^View: /)).not.toBeInTheDocument();
        });
    });

    describe('Hugging Face upload destination', () => {
        const renderHfApp = () => {
            let exportRequestBody: Record<string, unknown> | undefined;

            server.use(
                http.get('/api/projects/{project_id}', () => {
                    return HttpResponse.json(
                        getMockedProject({ task: { exclusive_labels: true, task_type: 'detection' } })
                    );
                }),
                http.get('/api/projects/{project_id}/dataset/statistics', () => {
                    const statistics = getMockedDatasetStatistics();

                    return HttpResponse.json({
                        ...statistics,
                        media_counts: { ...statistics.media_counts, videos: 2 },
                        annotations_counts: {
                            ...statistics.annotations_counts,
                            instances_per_label: [{ label_id: null, instances: 3 }],
                        },
                    });
                }),
                http.get('/api/projects/{project_id}/dataset/items', () => {
                    return HttpResponse.json({
                        pagination: { total: 0, offset: 0, limit: 0, count: 0 },
                        items: [],
                    });
                }),
                http.post('/api/jobs', async ({ request }) => {
                    exportRequestBody = (await request.json()) as Record<string, unknown>;

                    return HttpResponse.json(getMockedJob({ job_id: 'job-1' }));
                })
            );

            render(<ExportDatasetConfig dialogState={mockDialogState} datasetId={null} statistics={undefined} />);

            return () => exportRequestBody;
        };

        it('preselects the Zip archive destination and hides the repository fields', async () => {
            renderHfApp();

            expect(await screen.findByRole('radio', { name: 'Zip archive' })).toBeChecked();
            expect(screen.getByRole('radio', { name: 'Hugging Face' })).not.toBeChecked();
            expect(screen.queryByRole('textbox', { name: /Repository owner/ })).not.toBeInTheDocument();
            expect(screen.queryByText(/Your dataset will be published as/i)).not.toBeInTheDocument();
        });

        it('shows the repository fields when the Hugging Face destination is selected', async () => {
            renderHfApp();

            fireEvent.click(await screen.findByRole('radio', { name: 'Hugging Face' }));

            expect(screen.getByRole('textbox', { name: /Repository owner/ })).toBeVisible();
            expect(screen.getByRole('textbox', { name: /Dataset name/ })).toBeVisible();
            expect(screen.getByRole('radio', { name: 'Private (recommended)' })).toBeChecked();
            expect(screen.getByRole('radio', { name: 'Public' })).toBeVisible();
            expect(screen.getByRole('textbox', { name: /License \(optional\)/ })).toBeVisible();
            // The access token is asked for in a password-type field
            const apiKeyInput = document.querySelector("input[name='hf_api_key']") as HTMLInputElement;
            expect(apiKeyInput.type).toBe('password');
            expect(screen.getByText(/under the Hub identity of the access token/i)).toBeVisible();
        });

        it('composes the repository preview as the user types', async () => {
            renderHfApp();

            fireEvent.click(await screen.findByRole('radio', { name: 'Hugging Face' }));
            fireEvent.change(screen.getByRole('textbox', { name: /Repository owner/ }), {
                target: { value: 'acme' },
            });
            fireEvent.change(screen.getByRole('textbox', { name: /Dataset name/ }), {
                target: { value: 'fruits-coco' },
            });

            expect(screen.getByText('Your dataset will be published as acme/fruits-coco.')).toBeVisible();
        });

        it('keeps the format warnings driven by the format only', async () => {
            // The mocks report videos and empty-label instances: the warnings must still appear
            // for the lossy COCO format when the destination is Hugging Face.
            renderHfApp();

            fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
            fireEvent.click(screen.getByRole('radio', { name: 'Hugging Face' }));

            expect(await screen.findByText(VIDEO_WARNING)).toBeVisible();
            expect(screen.getByText(EMPTY_LABEL_WARNING_NO_OBJECT)).toBeVisible();
        });

        it('does not show format warnings for the Geti format with the Hugging Face destination', async () => {
            renderHfApp();

            fireEvent.click(await screen.findByRole('radio', { name: 'Hugging Face' }));

            expect(screen.queryByText(VIDEO_WARNING)).not.toBeInTheDocument();
            expect(screen.queryByText(EMPTY_LABEL_WARNING_NO_OBJECT)).not.toBeInTheDocument();
        });

        it('sends the destination and repository fields when submitting the export job', async () => {
            const getExportRequestBody = renderHfApp();

            fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
            fireEvent.click(screen.getByRole('radio', { name: 'Hugging Face' }));
            fireEvent.change(screen.getByRole('textbox', { name: /Repository owner/ }), {
                target: { value: 'acme' },
            });
            fireEvent.change(screen.getByRole('textbox', { name: /Dataset name/ }), {
                target: { value: 'fruits-coco' },
            });
            fireEvent.change(screen.getByRole('textbox', { name: /License \(optional\)/ }), {
                target: { value: 'Apache 2.0' },
            });
            fireEvent.change(document.querySelector("input[name='hf_api_key']") as HTMLInputElement, {
                target: { value: 'hf_secret_token' },
            });
            fireEvent.click(screen.getByRole('radio', { name: 'Public' }));
            fireEvent.click(screen.getByRole('button', { name: 'Export' }));

            await waitFor(() => expect(getExportRequestBody()).toBeDefined());
            expect(getExportRequestBody()).toEqual(
                expect.objectContaining({
                    parameters: expect.objectContaining({
                        export_format: 'coco',
                        destination: 'huggingface',
                        hf_destination: {
                            repository_owner: 'acme',
                            dataset_name: 'fruits-coco',
                            private: false,
                            license: 'Apache 2.0',
                            api_key: 'hf_secret_token',
                        },
                    }),
                })
            );
        });

        it('sends the zip destination without repository fields by default', async () => {
            const getExportRequestBody = renderHfApp();

            fireEvent.click(await screen.findByRole('radio', { name: 'COCO' }));
            fireEvent.click(screen.getByRole('button', { name: 'Export' }));

            await waitFor(() => expect(getExportRequestBody()).toBeDefined());
            const parameters = getExportRequestBody()?.parameters as Record<string, unknown>;
            expect(parameters).toEqual(expect.objectContaining({ export_format: 'coco', destination: 'zip' }));
            expect(parameters.hf_destination).toBeUndefined();
        });
    });
});
