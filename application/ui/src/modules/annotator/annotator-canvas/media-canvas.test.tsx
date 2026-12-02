// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { ZoomProvider } from '@/components/zoom/zoom.provider';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { getMockedMediaImage, getMockedOmePlane } from 'mocks/mock-media';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import { createQueryClient } from '../../../query-client/query-client';
import { loadImageQueryOptions } from '../hooks/use-load-image-query.hook';
import { MediaCanvas } from './media-canvas';

const mediaItem = getMockedMediaImage({ width: 100, height: 100 });
const image = new ImageData(new Uint8ClampedArray(4 * 100 * 100), 100, 100);

const renderApp = ({ isLoadingOverlay }: { isLoadingOverlay: boolean }) => {
    return render(
        <ZoomProvider>
            <MediaCanvas mediaItem={mediaItem} image={image} isLoadingOverlay={isLoadingOverlay} />
        </ZoomProvider>
    );
};

describe('MediaCanvas', () => {
    it('does not render a loading overlay by default', () => {
        renderApp({ isLoadingOverlay: false });

        expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    });

    it('renders the loading overlay outside of the zoom transform, so that it is not scaled with the media', () => {
        renderApp({ isLoadingOverlay: true });

        const overlay = screen.getByRole('progressbar');

        expect(overlay).toBeInTheDocument();
        expect(screen.getByTestId('zoom-transform')).not.toContainElement(overlay);
    });

    it('is busy until the media image has loaded', () => {
        renderApp({ isLoadingOverlay: false });

        expect(screen.getByTestId('media-canvas')).toHaveAttribute('aria-busy', 'true');
    });

    it('is not busy once the media image is loaded', () => {
        const queryClient = createQueryClient();
        queryClient.setQueryData(loadImageQueryOptions('123', mediaItem).queryKey, image);

        render(
            <ZoomProvider>
                <MediaCanvas mediaItem={mediaItem} image={image} />
            </ZoomProvider>,
            { queryClient }
        );

        expect(screen.getByTestId('media-canvas')).toHaveAttribute('aria-busy', 'false');
    });

    it('is busy for an OME plane until the rendered image loads', async () => {
        const omePlane = getMockedOmePlane({ id: 'ome-1', width: 1024, height: 768 });

        const { container } = render(
            <ZoomProvider>
                <MediaCanvas mediaItem={omePlane} image={image} />
            </ZoomProvider>
        );

        expect(screen.getByTestId('media-canvas')).toHaveAttribute('aria-busy', 'true');

        const img = await waitFor(() => {
            const element = container.querySelector('img');
            expect(element).toBeInTheDocument();
            return element as HTMLImageElement;
        });
        fireEvent.load(img);

        expect(screen.getByTestId('media-canvas')).toHaveAttribute('aria-busy', 'false');
    });

    it('shows an error alert when the rendered OME image fails to load', async () => {
        const omePlane = getMockedOmePlane({ id: 'ome-2', width: 1024, height: 768 });

        const { container } = render(
            <ZoomProvider>
                <MediaCanvas mediaItem={omePlane} image={image} />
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
                <MediaCanvas mediaItem={omePlane} image={image} />
            </ZoomProvider>
        );

        expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load OME image.');
    });
});
