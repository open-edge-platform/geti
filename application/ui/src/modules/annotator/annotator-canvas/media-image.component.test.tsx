// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { screen, waitFor } from '@testing-library/react';
import { getMockedMediaImage, getMockedOmePlane, getMockedVideo, getMockedVideoFrame } from 'mocks/mock-media';
import { render } from 'test-utils/render';

import { OmeProvider } from '../ome/ome-provider.component';
import { MediaImage } from './media-image.component';

rs.mock('../video-player/video-frame.component', () => ({
    VideoFrame: () => <div data-testid='video-frame' />,
}));

const makeImageData = (width: number, height: number): ImageData =>
    ({ width, height, data: new Uint8ClampedArray(width * height * 4) }) as ImageData;

describe('MediaImage', () => {
    it('renders a canvas for a full-resolution image', () => {
        const mediaItem = getMockedMediaImage({ width: 100, height: 100 });
        const image = makeImageData(100, 100);

        const { container } = render(<MediaImage image={image} mediaItem={mediaItem} />);

        expect(container.querySelector('canvas')).toBeInTheDocument();
        expect(container.querySelector('img')).not.toBeInTheDocument();
    });

    it('renders an img for a downscaled (non-full-resolution) image', () => {
        const mediaItem = getMockedMediaImage({ width: 200, height: 200 });
        // Image decoded at half resolution — not full-res.
        const image = makeImageData(100, 100);

        const { container } = render(<MediaImage image={image} mediaItem={mediaItem} />);

        expect(container.querySelector('img')).toBeInTheDocument();
        expect(container.querySelector('canvas')).not.toBeInTheDocument();
    });

    it('renders a canvas with a video-frame overlay for a video-frame media item', () => {
        const mediaItem = getMockedVideoFrame({ width: 400, height: 400 });
        const image = makeImageData(400, 400);

        const { container } = render(<MediaImage image={image} mediaItem={mediaItem} />);

        expect(container.querySelector('canvas')).toBeInTheDocument();
        expect(screen.getByTestId('video-frame')).toBeInTheDocument();
        expect(container.querySelector('img')).not.toBeInTheDocument();
    });

    it('renders a canvas with a video-frame overlay for a video media item', () => {
        const mediaItem = getMockedVideo({ width: 400, height: 400 });
        const image = makeImageData(400, 400);

        const { container } = render(<MediaImage image={image} mediaItem={mediaItem} />);

        expect(container.querySelector('canvas')).toBeInTheDocument();
        expect(screen.getByTestId('video-frame')).toBeInTheDocument();
        expect(container.querySelector('img')).not.toBeInTheDocument();
    });

    it('renders an img from OmeProvider stretched to level-0 dimensions for an OME plane', async () => {
        const mediaItem = getMockedOmePlane({ id: 'ome-1', width: 40000, height: 30000, z_index: 0, t_index: 0 });
        const image = makeImageData(1, 1);

        const { container } = render(
            <OmeProvider omePlane={mediaItem}>
                <MediaImage image={image} mediaItem={mediaItem} />
            </OmeProvider>
        );

        await waitFor(() => {
            const img = container.querySelector('img');
            expect(img).toBeInTheDocument();
            expect(img).toHaveAttribute('src', 'blob:mock-url');
            expect(img).toHaveAttribute('width', '40000');
            expect(img).toHaveAttribute('height', '30000');
        });
        expect(container.querySelector('canvas')).not.toBeInTheDocument();
    });
});
