// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { QueryClient } from '@tanstack/react-query';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { getMockedPipeline } from 'mocks/mock-pipeline';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { createQueryClient } from '../../../query-client/query-client';
import { DataCollection } from './data-collection.component';

describe('DataCollection', () => {
    const renderApp = (savePredictions = false, maxDatasetSize: number | null = 500, queryClient?: QueryClient) => {
        const pipelinePatchSpy = rs.fn();
        let pipeline = getMockedPipeline({
            data_collection: {
                max_dataset_size: maxDatasetSize,
                save_predictions: savePredictions,
                policies: [
                    { type: 'fixed_rate', rate: 12, enabled: true },
                    {
                        type: 'confidence_threshold',
                        confidence_threshold: 0.5,
                        min_sampling_interval: 2.5,
                        enabled: false,
                    },
                ],
            },
        });

        server.use(
            http.get('/api/projects/{project_id}/pipeline', () => HttpResponse.json(pipeline)),
            http.patch('/api/projects/{project_id}/pipeline', async ({ request }) => {
                const update = (await request.json()) as Partial<typeof pipeline>;
                pipelinePatchSpy(update);
                pipeline = { ...pipeline, data_collection: update.data_collection ?? pipeline.data_collection };

                return HttpResponse.json(pipeline);
            })
        );

        render(<DataCollection />, { queryClient });

        return pipelinePatchSpy;
    };

    beforeEach(() => {
        rs.resetAllMocks();
    });

    it('does not save predictions by default and toggles without changing collection policies', async () => {
        const user = userEvent.setup();
        const pipelinePatchSpy = renderApp();
        const toggle = await screen.findByRole('switch', { name: 'Save predictions as annotations' });

        expect(toggle).not.toBeChecked();
        await user.click(toggle);
        await waitFor(() => expect(toggle).toBeChecked());
        expect(pipelinePatchSpy).toHaveBeenLastCalledWith({
            data_collection: {
                max_dataset_size: 500,
                save_predictions: true,
                policies: [
                    { type: 'fixed_rate', rate: 12, enabled: true },
                    {
                        type: 'confidence_threshold',
                        confidence_threshold: 0.5,
                        min_sampling_interval: 2.5,
                        enabled: false,
                    },
                ],
            },
        });

        await user.click(toggle);
        await waitFor(() => expect(toggle).not.toBeChecked());
        expect(pipelinePatchSpy).toHaveBeenLastCalledWith({
            data_collection: expect.objectContaining({ save_predictions: false }),
        });
    });

    it('explains in a help popover how predictions are saved, without changing the setting', async () => {
        const user = userEvent.setup();
        const pipelinePatchSpy = renderApp();
        const toggle = await screen.findByRole('switch', { name: 'Save predictions as annotations' });

        await user.click(screen.getByRole('button', { name: 'Information' }));

        const help = await screen.findByRole('dialog', { name: 'Saving predictions as annotations' });
        expect(help).toHaveTextContent('automatically marked as annotated and reviewed');
        expect(help).toHaveTextContent('inaccurate predictions can reinforce model errors');
        expect(help).toHaveTextContent('open the image in the dataset and edit it there');
        expect(toggle).not.toBeChecked();
        expect(pipelinePatchSpy).not.toHaveBeenCalled();
    });

    it('shows an unlimited dataset size as an empty field and keeps it unlimited', async () => {
        const user = userEvent.setup();
        const pipelinePatchSpy = renderApp(false, null);
        const toggle = await screen.findByRole('switch', { name: 'Save predictions as annotations' });
        const sizeInput = screen.getByLabelText('Size');

        expect(sizeInput).toHaveValue('');
        await user.click(toggle);

        await waitFor(() => expect(toggle).toBeChecked());
        expect(pipelinePatchSpy).toHaveBeenCalledWith({
            data_collection: expect.objectContaining({ save_predictions: true, max_dataset_size: null }),
        });
        expect(sizeInput).toHaveValue('');
    });

    it('sets and removes the dataset size limit', async () => {
        const user = userEvent.setup();
        const pipelinePatchSpy = renderApp(false, null);
        const sizeInput = await screen.findByLabelText('Size');

        await user.type(sizeInput, '700');
        await user.tab();

        await waitFor(() =>
            expect(pipelinePatchSpy).toHaveBeenLastCalledWith({
                data_collection: expect.objectContaining({ max_dataset_size: 700 }),
            })
        );
        await waitFor(() => expect(sizeInput).not.toBeDisabled());
        expect(sizeInput).toHaveValue('700');

        await user.clear(sizeInput);
        await user.tab();

        await waitFor(() =>
            expect(pipelinePatchSpy).toHaveBeenLastCalledWith({
                data_collection: expect.objectContaining({ max_dataset_size: null }),
            })
        );
        await waitFor(() => expect(sizeInput).not.toBeDisabled());
        expect(sizeInput).toHaveValue('');
        expect(pipelinePatchSpy).toHaveBeenCalledTimes(2);
    });

    it('keeps the previous setting when updating the pipeline fails', async () => {
        const user = userEvent.setup();
        renderApp();
        const request = rs.fn();
        server.use(
            http.patch('/api/projects/{project_id}/pipeline', () => {
                request();
                return new HttpResponse(null, { status: 500 });
            })
        );
        const toggle = await screen.findByRole('switch', { name: 'Save predictions as annotations' });

        await user.click(toggle);

        await waitFor(() => expect(request).toHaveBeenCalledOnce());
        await waitFor(() => expect(toggle).not.toBeDisabled());
        expect(toggle).not.toBeChecked();
    });

    it('restores the saved confidence threshold when saving fails', async () => {
        const user = userEvent.setup();
        renderApp();

        await user.click(await screen.findByRole('switch', { name: 'Confidence threshold' }));
        const slider = screen.getByRole('slider', { name: 'Threshold' });
        await waitFor(() => expect(slider).toBeEnabled());
        expect(slider).toHaveValue('0.5');

        const request = rs.fn();
        server.use(
            http.patch('/api/projects/{project_id}/pipeline', async ({ request: patchRequest }) => {
                request(await patchRequest.json());
                return new HttpResponse(null, { status: 500 });
            })
        );

        act(() => slider.focus());
        await user.keyboard('{End}');

        await waitFor(() => {
            expect(request).toHaveBeenCalledWith({
                data_collection: expect.objectContaining({
                    policies: expect.arrayContaining([
                        expect.objectContaining({ type: 'confidence_threshold', confidence_threshold: 1 }),
                    ]),
                }),
            });
        });
        await waitFor(() => expect(slider).toHaveValue('0.5'));
    });

    it('renders Frames and Seconds fields for capture rate', async () => {
        renderApp();

        expect(await screen.findByLabelText('Frames')).toBeVisible();
        expect(screen.getByLabelText('Seconds')).toBeVisible();
        expect(screen.queryByLabelText('Rate')).not.toBeInTheDocument();
    });

    it('uses the refreshed capture rate when changing the sampling interval', async () => {
        const user = userEvent.setup();
        const queryClient = createQueryClient();
        const pipelinePatchSpy = renderApp(false, 500, queryClient);
        const framesInput = await screen.findByLabelText('Frames');
        const secondsInput = screen.getByLabelText('Seconds');

        expect(framesInput).toHaveValue('12');

        const updatedPipeline = getMockedPipeline({
            data_collection: {
                max_dataset_size: 700,
                save_predictions: false,
                policies: [{ type: 'fixed_rate', rate: 8, enabled: true }],
            },
        });
        server.use(http.get('/api/projects/{project_id}/pipeline', () => HttpResponse.json(updatedPipeline)));
        await act(() => queryClient.invalidateQueries());
        await waitFor(() => expect(screen.getByLabelText('Size')).toHaveValue('700'));

        expect(framesInput).toHaveValue('8');

        await user.clear(secondsInput);
        await user.type(secondsInput, '2');
        await user.tab();

        await waitFor(() => {
            expect(pipelinePatchSpy).toHaveBeenCalledWith({
                data_collection: expect.objectContaining({
                    policies: expect.arrayContaining([expect.objectContaining({ type: 'fixed_rate', rate: 4 })]),
                }),
            });
        });
    });

    it.each([false, true])('preserves save_predictions=%s when changing capture rate', async (savePredictions) => {
        const pipelinePatchSpy = renderApp(savePredictions);

        const framesInput = await screen.findByLabelText('Frames');
        const secondsInput = screen.getByLabelText('Seconds');

        await userEvent.clear(framesInput);
        await userEvent.type(framesInput, '6');
        framesInput.blur();

        await waitFor(() => {
            expect(pipelinePatchSpy).toHaveBeenCalledWith(
                expect.objectContaining({
                    data_collection: expect.objectContaining({
                        save_predictions: savePredictions,
                        policies: expect.arrayContaining([
                            expect.objectContaining({
                                type: 'fixed_rate',
                                rate: 6, // 6 frames / 1 second
                            }),
                        ]),
                    }),
                })
            );
        });

        await userEvent.clear(secondsInput);
        await userEvent.type(secondsInput, '3');
        secondsInput.blur();

        await waitFor(() => {
            expect(pipelinePatchSpy).toHaveBeenLastCalledWith(
                expect.objectContaining({
                    data_collection: expect.objectContaining({
                        save_predictions: savePredictions,
                        policies: expect.arrayContaining([
                            expect.objectContaining({
                                type: 'fixed_rate',
                                rate: 2, // 6 frames / 3 seconds
                            }),
                        ]),
                    }),
                })
            );
        });

        expect(pipelinePatchSpy).toHaveBeenCalledTimes(2);
    });
});
