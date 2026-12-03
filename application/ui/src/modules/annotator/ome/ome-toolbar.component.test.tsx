// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import { ZoomProvider } from '@/components/zoom/zoom.provider';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { getMockedOmePlane } from 'mocks/mock-media';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { OmeMediaCanvas } from '../annotator-canvas/ome-media-canvas';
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
});
