// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { ZoomProvider } from '@/components/zoom/zoom.provider';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { getMockedOmePlane } from 'mocks/mock-media';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { OmeMediaCanvas } from './ome-media-canvas';

describe('OmeMediaCanvas', () => {
    it('renders the selected pyramid level stretched to full media dimensions and clears busy on load', async () => {
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(
                    getMockedOmeImageMetadata({
                        size_x: 40000,
                        size_y: 30000,
                        pyramid_levels: [
                            { level: 0, width: 40000, height: 30000, scale: [1, 1, 1, 1, 1] },
                            { level: 1, width: 10000, height: 7500, scale: [4, 4, 1, 1, 1] },
                            { level: 2, width: 2500, height: 1875, scale: [16, 16, 1, 1, 1] },
                        ],
                    })
                )
            )
        );
        const omePlane = getMockedOmePlane({ id: 'ome-1', width: 40000, height: 30000, z_index: 2, t_index: 1 });

        const { container } = render(
            <ZoomProvider>
                <OmeMediaCanvas mediaItem={omePlane} />
            </ZoomProvider>
        );

        expect(screen.getByTestId('media-canvas')).toHaveAttribute('aria-busy', 'true');

        const img = await waitFor(() => {
            const element = container.querySelector('img');
            expect(element).toBeInTheDocument();
            return element as HTMLImageElement;
        });

        expect(img.getAttribute('src')).toContain('/api/projects/123/dataset/media/ome-1/render?z=2&t=1&level=2');
        expect(img).toHaveAttribute('width', '40000');
        expect(img).toHaveAttribute('height', '30000');
        expect(container.querySelector('canvas')).not.toBeInTheDocument();

        fireEvent.load(img);
        expect(screen.getByTestId('media-canvas')).toHaveAttribute('aria-busy', 'false');
    });

    it('shows an error alert when the rendered OME image fails to load', async () => {
        const omePlane = getMockedOmePlane({ id: 'ome-2', width: 1024, height: 768 });

        const { container } = render(
            <ZoomProvider>
                <OmeMediaCanvas mediaItem={omePlane} />
            </ZoomProvider>
        );

        const img = await waitFor(() => {
            const element = container.querySelector('img');
            expect(element).toBeInTheDocument();
            return element as HTMLImageElement;
        });
        fireEvent.error(img);

        expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load OME image.');
    });

    it('shows an error alert when OME metadata fails to load', async () => {
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json({ detail: 'Server error' } as never, { status: 500 })
            )
        );
        const omePlane = getMockedOmePlane({ id: 'ome-3', width: 1024, height: 768 });

        render(
            <ZoomProvider>
                <OmeMediaCanvas mediaItem={omePlane} />
            </ZoomProvider>
        );

        expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load OME image.');
    });
});
