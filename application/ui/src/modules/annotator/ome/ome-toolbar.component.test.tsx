// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import { ZoomProvider } from '@/components/zoom/zoom.provider';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { getMockedOmePlane } from 'mocks/mock-media';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';
import { HttpResponse } from 'msw';
import { render, renderHook } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { createQueryClient, getQueryKey } from '../../../query-client/query-client';
import { OmeMediaCanvas } from '../annotator-canvas/ome-media-canvas';
import { omeChannelViewQueryOptions, useOmeChannelViewMutations } from './api/use-ome-queries';
import { OmeToolbar } from './ome-toolbar.component';

describe('OmeToolbar', () => {
    it('renders Z/T sliders from plane dimensions, saves channel view via PUT, and updates canvas render URL', async () => {
        const user = userEvent.setup();
        const plane = getMockedOmePlane({ id: 'ome-1', size_z: 10, size_c: 2, size_t: 4, z_index: 2, t_index: 1 });
        const savedPayloads: unknown[] = [];

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(
                    getMockedOmeImageMetadata({
                        size_z: 10,
                        size_c: 2,
                        size_t: 4,
                        channels: [
                            {
                                index: 0,
                                name: 'DAPI',
                                color: '#3B6CFF',
                                window: { min: 0, max: 4095, start: 0, end: 4095 },
                            },
                            {
                                index: 1,
                                name: 'GFP',
                                color: '#27C46A',
                                window: { min: 0, max: 4095, start: 0, end: 4095 },
                            },
                        ],
                    })
                )
            ),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                HttpResponse.json({
                    is_default: true,
                    settings: [
                        { channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2400 },
                        { channel: 1, color: '#27C46A', enabled: true, window_min: 200, window_max: 3000 },
                    ],
                })
            ),
            http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async ({ request }) => {
                const body = await request.json();
                savedPayloads.push(body);

                return HttpResponse.json({ ...body, is_default: false });
            })
        );

        const { container } = render(
            <ZoomProvider>
                <OmeMediaCanvas mediaItem={plane} />
                <OmeToolbar plane={plane} onSelectPlane={rs.fn()} />
            </ZoomProvider>
        );

        expect(await screen.findByRole('slider', { name: 'Z slice' })).toHaveValue('2');
        expect(screen.getByRole('slider', { name: 'Time point' })).toHaveValue('1');

        await waitFor(() => {
            const src = container.querySelector('img')?.getAttribute('src') ?? '';
            expect(new URL(src).searchParams.get('c')).toBe('0|100:2400$3B6CFF,1|200:3000$27C46A');
        });

        await user.click(screen.getByRole('button', { name: 'Channels' }));
        const gfpSwitch = await screen.findByRole('switch', { name: 'GFP' });
        expect(gfpSwitch).toBeChecked();
        expect(screen.getByRole('group', { name: 'Display range (DAPI)' })).toBeInTheDocument();
        expect(screen.getByRole('group', { name: 'Display range (GFP)' })).toBeInTheDocument();

        await user.click(gfpSwitch);

        await waitFor(() => expect(savedPayloads).toHaveLength(1));
        expect(savedPayloads[0]).toEqual({
            settings: [
                { channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2400 },
                { channel: 1, color: '#27C46A', enabled: false, window_min: 200, window_max: 3000 },
            ],
        });

        await waitFor(() => {
            const src = container.querySelector('img')?.getAttribute('src') ?? '';
            expect(new URL(src).searchParams.get('c')).toBe('0|100:2400$3B6CFF');
        });
    });

    it('hides singleton Z/T sliders, falls back on missing channel names, and shows overflow swatch count', async () => {
        const user = userEvent.setup();
        const plane = getMockedOmePlane({ id: 'ome-2' });

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(
                    getMockedOmeImageMetadata({
                        size_z: 1,
                        size_c: 6,
                        size_t: 1,
                        pixel_type: 'float',
                        channels: [],
                    })
                )
            ),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                HttpResponse.json({
                    is_default: false,
                    settings: Array.from({ length: 6 }, (_, index) => ({
                        channel: index,
                        color: '#FFFFFF',
                        enabled: true,
                        window_min: 0.1,
                        window_max: 0.9,
                    })),
                })
            )
        );

        render(<OmeToolbar plane={plane} onSelectPlane={rs.fn()} />);

        const channelsButton = await screen.findByRole('button', { name: 'Channels' });
        expect(channelsButton).toHaveTextContent('+2');
        expect(screen.queryByRole('slider', { name: 'Z slice' })).not.toBeInTheDocument();
        expect(screen.queryByRole('slider', { name: 'Time point' })).not.toBeInTheDocument();

        await user.click(channelsButton);
        await screen.findByRole('switch', { name: 'Channel 0' });
        for (let index = 0; index < 6; index++) {
            expect(screen.getByRole('switch', { name: `Channel ${index}` })).toBeChecked();
        }
    });

    it('rolls back channel settings and shows an error toast when saving fails', async () => {
        const user = userEvent.setup();
        const plane = getMockedOmePlane({ id: 'ome-3' });

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(
                    getMockedOmeImageMetadata({
                        size_c: 1,
                        channels: [
                            {
                                index: 0,
                                name: 'DAPI',
                                color: '#3B6CFF',
                                window: { min: 0, max: 4095, start: 0, end: 4095 },
                            },
                        ],
                    })
                )
            ),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                HttpResponse.json({
                    is_default: true,
                    settings: [{ channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2400 }],
                })
            ),
            http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                HttpResponse.json({ detail: 'Server error' } as never, { status: 500 })
            )
        );

        render(<OmeToolbar plane={plane} onSelectPlane={rs.fn()} />);

        await user.click(await screen.findByRole('button', { name: 'Channels' }));
        const dapiSwitch = await screen.findByRole('switch', { name: 'DAPI' });
        expect(dapiSwitch).toBeChecked();

        await user.click(dapiSwitch);

        await waitFor(() => expect(dapiSwitch).toBeChecked());
        expect(await screen.findByText('Server error')).toBeVisible();
    });

    it('serializes rapid channel edits so an earlier response does not overwrite a newer edit', async () => {
        const user = userEvent.setup();
        const plane = getMockedOmePlane({ id: 'ome-4' });
        const firstSave = Promise.withResolvers<void>();
        const savedPayloads: Array<{ settings: Array<{ channel: number; enabled: boolean }> }> = [];

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(
                    getMockedOmeImageMetadata({
                        size_c: 2,
                        channels: [
                            {
                                index: 0,
                                name: 'DAPI',
                                color: '#3B6CFF',
                                window: { min: 0, max: 4095, start: 0, end: 4095 },
                            },
                            {
                                index: 1,
                                name: 'GFP',
                                color: '#27C46A',
                                window: { min: 0, max: 4095, start: 0, end: 4095 },
                            },
                        ],
                    })
                )
            ),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                HttpResponse.json({
                    is_default: true,
                    settings: [
                        { channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2400 },
                        { channel: 1, color: '#27C46A', enabled: true, window_min: 200, window_max: 3000 },
                    ],
                })
            ),
            http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async ({ request }) => {
                const body = await request.json();
                savedPayloads.push(body);

                if (savedPayloads.length === 1) {
                    await firstSave.promise;
                }

                return HttpResponse.json({ ...body, is_default: false });
            })
        );

        render(<OmeToolbar plane={plane} onSelectPlane={rs.fn()} />);

        await user.click(await screen.findByRole('button', { name: 'Channels' }));
        const dapiSwitch = await screen.findByRole('switch', { name: 'DAPI' });
        const gfpSwitch = screen.getByRole('switch', { name: 'GFP' });

        await user.click(dapiSwitch);
        await waitFor(() => expect(savedPayloads).toHaveLength(1));

        await user.click(gfpSwitch);
        expect(dapiSwitch).not.toBeChecked();
        expect(gfpSwitch).not.toBeChecked();
        // Second PUT waits for the first PUT to settle (serialized by mutation scope).
        expect(savedPayloads).toHaveLength(1);

        firstSave.resolve();

        await waitFor(() => expect(savedPayloads).toHaveLength(2));
        expect(savedPayloads[1].settings.map(({ enabled }) => enabled)).toEqual([false, false]);
        expect(dapiSwitch).not.toBeChecked();
        expect(gfpSwitch).not.toBeChecked();
    });

    it('keeps a newer channel edit visible after reopening the same image', async () => {
        const mediaId = 'ome-reopened';
        const queryClient = createQueryClient();
        const { queryKey } = omeChannelViewQueryOptions('123', mediaId);
        const channel = { channel: 0, enabled: true, color: '#3B6CFF', window_min: 0, window_max: 4095 };
        const firstSettings = [{ ...channel, enabled: false }];
        const latestSettings = [{ ...channel, color: '#27C46A' }];
        const firstSave = Promise.withResolvers<void>();
        const latestSave = Promise.withResolvers<void>();
        const requests = rs.fn();

        server.use(
            http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async ({ request }) => {
                requests();
                const body = await request.json();
                await (requests.mock.calls.length === 1 ? firstSave.promise : latestSave.promise);

                return HttpResponse.json({ ...body, is_default: false });
            })
        );

        const original = renderHook(() => useOmeChannelViewMutations(mediaId), { queryClient });

        try {
            act(() => original.result.current.saveChannelView(firstSettings));
            await waitFor(() => expect(requests).toHaveBeenCalledTimes(1));
            original.unmount();

            const reopened = renderHook(() => useOmeChannelViewMutations(mediaId), { queryClient });
            act(() => reopened.result.current.saveChannelView(latestSettings));
            await waitFor(() =>
                expect(queryClient.getQueryData(queryKey)).toEqual({ settings: latestSettings, is_default: false })
            );
            expect(requests).toHaveBeenCalledTimes(1);

            firstSave.resolve();
            await waitFor(() => expect(requests).toHaveBeenCalledTimes(2));
            expect(queryClient.getQueryData(queryKey)).toEqual({ settings: latestSettings, is_default: false });

            latestSave.resolve();
            await waitFor(() => expect(reopened.result.current.isPending).toBe(false));
        } finally {
            firstSave.resolve();
            latestSave.resolve();
        }
    });

    it('changes Z and T planes independently while preserving the other axis', async () => {
        const user = userEvent.setup();
        const plane = getMockedOmePlane({ id: 'ome-5', size_z: 5, size_t: 4, z_index: 1, t_index: 2 });
        const onSelectPlane = rs.fn();

        const StatefulToolbar = () => {
            const [current, setCurrent] = useState(plane);

            return (
                <OmeToolbar
                    plane={current}
                    onSelectPlane={(next) => {
                        onSelectPlane(next);
                        setCurrent(next);
                    }}
                />
            );
        };

        render(<StatefulToolbar />);

        const zSlider = await screen.findByRole('slider', { name: 'Z slice' });
        act(() => zSlider.focus());
        await user.keyboard('{ArrowRight}');
        await waitFor(() => expect(onSelectPlane).toHaveBeenLastCalledWith({ ...plane, z_index: 2 }));

        const tSlider = screen.getByRole('slider', { name: 'Time point' });
        act(() => tSlider.focus());
        await user.keyboard('{ArrowRight}');
        await waitFor(() => expect(onSelectPlane).toHaveBeenLastCalledWith({ ...plane, z_index: 2, t_index: 3 }));
    });

    describe('reset to defaults', () => {
        const defaultSettings = [{ channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2400 }];
        const customSettings = [{ ...defaultSettings[0], enabled: false }];
        const dapiMetadata = getMockedOmeImageMetadata({
            size_c: 1,
            channels: [
                { index: 0, name: 'DAPI', color: '#3B6CFF', window: { min: 0, max: 4095, start: 0, end: 4095 } },
            ],
        });

        it('resets channel settings via DELETE, updates the canvas render URL, and disables reset again', async () => {
            const user = userEvent.setup();
            const plane = getMockedOmePlane({ id: 'ome-6', size_c: 1 });
            const deleteCalls = rs.fn();

            server.use(
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                    HttpResponse.json(dapiMetadata)
                ),
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                    HttpResponse.json({ is_default: false, settings: customSettings })
                ),
                http.delete('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () => {
                    deleteCalls();
                    return HttpResponse.json({ is_default: true, settings: defaultSettings });
                })
            );

            const { container } = render(
                <ZoomProvider>
                    <OmeMediaCanvas mediaItem={plane} />
                    <OmeToolbar plane={plane} onSelectPlane={rs.fn()} />
                </ZoomProvider>
            );

            await user.click(await screen.findByRole('button', { name: 'Channels' }));
            const resetButton = await screen.findByRole('button', { name: 'Reset to defaults' });
            const dapiSwitch = screen.getByRole('switch', { name: 'DAPI' });

            expect(dapiSwitch).not.toBeChecked();
            expect(resetButton).toBeEnabled();
            await waitFor(() => {
                const src = container.querySelector('img')?.getAttribute('src') ?? '';
                expect(new URL(src).searchParams.get('c')).toBe('');
            });

            await user.click(resetButton);

            await waitFor(() => expect(deleteCalls).toHaveBeenCalledTimes(1));
            await waitFor(() => expect(dapiSwitch).toBeChecked());
            expect(resetButton).toBeDisabled();
            await waitFor(() => {
                const src = container.querySelector('img')?.getAttribute('src') ?? '';
                expect(new URL(src).searchParams.get('c')).toBe('0|100:2400$3B6CFF');
            });
        });

        it('keeps current settings and shows an error toast when resetting fails', async () => {
            const user = userEvent.setup();
            const plane = getMockedOmePlane({ id: 'ome-7', size_c: 1 });

            server.use(
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                    HttpResponse.json(dapiMetadata)
                ),
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                    HttpResponse.json({ is_default: false, settings: customSettings })
                ),
                http.delete('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                    HttpResponse.json({ detail: 'Reset failed' } as never, { status: 500 })
                )
            );

            render(<OmeToolbar plane={plane} onSelectPlane={rs.fn()} />);

            await user.click(await screen.findByRole('button', { name: 'Channels' }));
            const resetButton = await screen.findByRole('button', { name: 'Reset to defaults' });
            const dapiSwitch = screen.getByRole('switch', { name: 'DAPI' });

            await user.click(resetButton);

            expect(await screen.findByText('Reset failed')).toBeVisible();
            expect(dapiSwitch).not.toBeChecked();
            expect(resetButton).toBeEnabled();
        });

        it('queues an edit after an in-flight reset without letting the earlier reset overwrite it', async () => {
            const user = userEvent.setup();
            const plane = getMockedOmePlane({ id: 'ome-8', size_c: 1 });
            const resetDeferred = Promise.withResolvers<void>();
            const requestOrder: string[] = [];

            server.use(
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                    HttpResponse.json(dapiMetadata)
                ),
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                    HttpResponse.json({ is_default: false, settings: defaultSettings })
                ),
                http.delete('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async () => {
                    requestOrder.push('DELETE');
                    await resetDeferred.promise;
                    return HttpResponse.json({ is_default: true, settings: defaultSettings });
                }),
                http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async ({ request }) => {
                    requestOrder.push('PUT');
                    return HttpResponse.json({ ...(await request.json()), is_default: false });
                })
            );

            render(<OmeToolbar plane={plane} onSelectPlane={rs.fn()} />);

            await user.click(await screen.findByRole('button', { name: 'Channels' }));
            const resetButton = await screen.findByRole('button', { name: 'Reset to defaults' });
            const dapiSwitch = screen.getByRole('switch', { name: 'DAPI' });

            await user.click(resetButton);
            await waitFor(() => expect(requestOrder).toEqual(['DELETE']));
            expect(resetButton).toBeDisabled();

            await user.click(dapiSwitch);
            expect(requestOrder).toEqual(['DELETE']);
            expect(resetButton).toBeDisabled();

            resetDeferred.resolve();

            await waitFor(() => expect(requestOrder).toEqual(['DELETE', 'PUT']));
            expect(dapiSwitch).not.toBeChecked();
            await waitFor(() => expect(resetButton).toBeEnabled());
        });

        it('invalidates cached SAM embeddings for this OME image on channel save and reset', async () => {
            const user = userEvent.setup();
            const plane = getMockedOmePlane({ id: 'ome-9', size_c: 1 });
            const queryClient = createQueryClient();
            const targetEmbeddingsKey = getQueryKey([
                'get',
                '/api/projects/{project_id}/dataset/media/{media_id}/embeddings',
                { params: { path: { project_id: '123', media_id: plane.id }, query: { z: 2, t: 1 } } },
            ]);
            const otherEmbeddingsKey = getQueryKey([
                'get',
                '/api/projects/{project_id}/dataset/media/{media_id}/embeddings',
                { params: { path: { project_id: '123', media_id: 'other-ome' }, query: { z: 0, t: 0 } } },
            ]);
            queryClient.setQueryData(targetEmbeddingsKey, {});
            queryClient.setQueryData(otherEmbeddingsKey, {});

            server.use(
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                    HttpResponse.json(dapiMetadata)
                ),
                http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                    HttpResponse.json({ is_default: true, settings: defaultSettings })
                ),
                http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async ({ request }) =>
                    HttpResponse.json({ ...(await request.json()), is_default: false })
                ),
                http.delete('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                    HttpResponse.json({ is_default: true, settings: defaultSettings })
                )
            );

            render(<OmeToolbar plane={plane} onSelectPlane={rs.fn()} />, { queryClient });

            await user.click(await screen.findByRole('button', { name: 'Channels' }));
            const dapiSwitch = await screen.findByRole('switch', { name: 'DAPI' });
            const resetButton = screen.getByRole('button', { name: 'Reset to defaults' });

            await user.click(dapiSwitch);
            await waitFor(() => expect(queryClient.getQueryState(targetEmbeddingsKey)?.isInvalidated).toBe(true));
            expect(queryClient.getQueryState(otherEmbeddingsKey)?.isInvalidated).toBe(false);

            queryClient.setQueryData(targetEmbeddingsKey, {});
            expect(queryClient.getQueryState(targetEmbeddingsKey)?.isInvalidated).toBe(false);

            await user.click(resetButton);
            await waitFor(() => expect(queryClient.getQueryState(targetEmbeddingsKey)?.isInvalidated).toBe(true));
            expect(queryClient.getQueryState(otherEmbeddingsKey)?.isInvalidated).toBe(false);
        });
    });
});
