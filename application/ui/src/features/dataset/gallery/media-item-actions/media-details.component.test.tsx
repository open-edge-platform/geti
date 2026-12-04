// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { AnnotatedOmePlane, AnnotatedVideoFrame, MediaOmeImage } from '@/api/types';
import { DialogContainer } from '@geti-ui/ui';
import type { QueryClient } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { getMockedOmeImage, getMockedVideo } from 'mocks/mock-media';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../../api/utils';
import { server } from '../../../../msw-node-setup';
import { createQueryClient } from '../../../../query-client/query-client';
import { MediaDetails } from './media-details.component';

rs.mock('hooks/use-project-identifier.hook', () => ({ useProjectIdentifier: () => 'project-123' }));

const getValue = (label: string) => screen.getByText(label, { selector: 'dt' }).nextElementSibling;

describe('MediaDetails', () => {
    it('shows video metadata, retries annotation loading across all frames and closes', async () => {
        const user = userEvent.setup();
        const onClose = rs.fn();
        const requestedRange = rs.fn();
        const item = getMockedVideo({
            name: 'boxes.v2',
            format: 'mp4',
            width: 1920,
            height: 1080,
            size: 1500000,
            fps: 29.97,
            duration: 12.5,
            frame_count: 400,
            annotation_status: { has_annotations: true, annotated_video_frames: 1 },
        });
        const frames: AnnotatedVideoFrame[] = [
            {
                media_id: 'frame-399',
                frame_index: 399,
                annotation_data: {
                    annotations: [
                        { shape: { type: 'full_image' }, labels: [{ id: 'label-1' }] },
                        { shape: { type: 'full_image' }, labels: [{ id: 'label-1' }] },
                    ],
                    user_reviewed: true,
                    subset: 'training',
                },
            },
        ];
        server.use(
            http.get(
                '/api/projects/{project_id}/dataset/media/{media_id}/frames',
                () => new HttpResponse(null, { status: 500 })
            )
        );
        render(
            <DialogContainer onDismiss={onClose}>
                <MediaDetails item={item} onClose={onClose} />
            </DialogContainer>
        );

        expect(screen.getByRole('dialog', { name: 'Details' })).toBeVisible();
        expect(screen.getByRole('heading', { name: 'boxes.v2.mp4' })).toHaveAttribute('title', 'boxes.v2.mp4');
        expect(screen.getByRole('img')).toHaveAttribute(
            'src',
            expect.stringContaining(`/api/projects/project-123/dataset/media/${item.id}/thumbnail`)
        );
        expect(getValue('Annotations')).toHaveTextContent('Loading...');
        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('Unavailable'));
        expect(screen.getByRole('status')).toHaveTextContent('Annotated');
        expect(getValue('Annotated frames')).toHaveTextContent('1');

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/frames', ({ request }) => {
                const params = new URL(request.url).searchParams;
                requestedRange(params.get('frame_index_from'), params.get('frame_index_to'));
                const from = Number(params.get('frame_index_from') ?? 0);
                const to = Number(params.get('frame_index_to') ?? 50);
                return HttpResponse.json(
                    frames.filter((frame) => frame.frame_index >= from && frame.frame_index <= to)
                );
            })
        );
        await user.click(screen.getByRole('button', { name: 'Retry' }));
        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('2'));
        expect(getValue('Unique labels')).toHaveTextContent('1');
        expect(requestedRange).toHaveBeenCalledWith('0', '399');
        expect(getValue('Resolution')).toHaveTextContent('1920 × 1080 px');
        expect(getValue('File size')).toHaveTextContent('1.5 MB');
        expect(getValue('Format')).toHaveTextContent('MP4');
        expect(getValue('Media type')).toHaveTextContent('Video');
        expect(getValue('Total frames')).toHaveTextContent('400');
        expect(getValue('Frame rate')).toHaveTextContent('29.97 FPS');
        expect(getValue('Duration')).toHaveTextContent('00:12');
        await user.click(screen.getByRole('button', { name: 'Close' }));
        expect(onClose).toHaveBeenCalledTimes(1);
    });
});

describe('MediaDetails for an OME image', () => {
    const getPlane = (index: number, labelId: string): AnnotatedOmePlane => ({
        media_id: `plane-${index}`,
        ome_image_id: 'ome-1',
        z_index: index,
        t_index: 0,
        annotation_data: {
            annotations: [{ shape: { type: 'full_image' }, labels: [{ id: labelId }] }],
            user_reviewed: true,
            subset: 'training',
        },
    });

    const mockPlanes = (planes: AnnotatedOmePlane[], onRequest: (limit: string, offset: string) => void = () => {}) =>
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/planes', ({ request }) => {
                const params = new URL(request.url).searchParams;
                const limit = Number(params.get('limit'));
                const offset = Number(params.get('offset'));
                onRequest(String(limit), String(offset));
                const items = planes.slice(offset, offset + limit);

                return HttpResponse.json({
                    items,
                    pagination: { limit, offset, total: planes.length, count: items.length },
                });
            })
        );

    const renderOmeDetails = (item: MediaOmeImage, queryClient?: QueryClient) =>
        render(
            <DialogContainer onDismiss={rs.fn()}>
                <MediaDetails item={item} onClose={rs.fn()} />
            </DialogContainer>,
            { queryClient }
        );

    it('shows the OME metadata and the annotations of its planes', async () => {
        const item = getMockedOmeImage({
            name: 'cells',
            format: 'ome.tiff',
            width: 1024,
            height: 768,
            size: 2500000,
            size_z: 5,
            size_c: 3,
            size_t: 2,
            annotation_status: { has_annotations: true, annotated_ome_planes: 2 },
        });
        mockPlanes([getPlane(0, 'label-1'), getPlane(1, 'label-2')]);
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(
                    getMockedOmeImageMetadata({
                        pixel_type: 'uint8',
                        pyramid_levels: [
                            { level: 0, width: 1024, height: 768, scale: [1, 1, 1, 1, 1] },
                            { level: 1, width: 512, height: 384, scale: [1, 1, 1, 2, 2] },
                            { level: 2, width: 256, height: 192, scale: [1, 1, 1, 4, 4] },
                        ],
                    })
                )
            )
        );

        renderOmeDetails(item);

        expect(await screen.findByRole('heading', { name: 'cells.ome.tiff' })).toBeVisible();
        expect(getValue('Annotations')).toHaveTextContent('Loading...');
        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('2'));
        expect(getValue('Unique labels')).toHaveTextContent('2');
        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('uint8'));
        expect(getValue('Pyramid levels')).toHaveTextContent('3');
        expect(getValue('Resolution')).toHaveTextContent('1024 × 768 px');
        expect(getValue('File size')).toHaveTextContent('2.5 MB');
        expect(getValue('Format')).toHaveTextContent('OME.TIFF');
        expect(getValue('Media type')).toHaveTextContent('OME image');
        expect(getValue('Dimensions')).toHaveTextContent('Z: 5, C: 3, T: 2');
        expect(getValue('Annotated planes')).toHaveTextContent('2');
        expect(screen.getByRole('status')).toHaveTextContent('Annotated');
        expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    });

    it('collects the annotated planes across every page', async () => {
        const requests = rs.fn();
        const planes = Array.from({ length: 150 }, (_, index) =>
            getPlane(index, index % 3 === 0 ? 'label-1' : 'label-2')
        );
        const annotationsRequest = rs.fn();
        mockPlanes(planes, requests);
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/annotations', () => {
                annotationsRequest();
                return HttpResponse.json({ annotations: [], user_reviewed: true, subset: 'unassigned' });
            })
        );

        renderOmeDetails(
            getMockedOmeImage({ annotation_status: { has_annotations: true, annotated_ome_planes: 150 } })
        );

        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('150'));
        expect(getValue('Unique labels')).toHaveTextContent('2');
        expect(requests.mock.calls).toEqual([
            ['100', '0'],
            ['100', '100'],
        ]);
        expect(annotationsRequest).not.toHaveBeenCalled();
    });

    it('stops paginating when a page comes back empty although more planes are announced', async () => {
        const requests = rs.fn();
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/planes', ({ request }) => {
                const params = new URL(request.url).searchParams;
                requests();
                return HttpResponse.json({
                    items: [],
                    pagination: { limit: Number(params.get('limit')), offset: 0, total: 10, count: 0 },
                });
            })
        );

        renderOmeDetails(getMockedOmeImage({ annotation_status: { has_annotations: true, annotated_ome_planes: 10 } }));

        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('0'));
        expect(requests).toHaveBeenCalledTimes(1);
    });

    it('retries the failed requests', async () => {
        const user = userEvent.setup();
        server.use(
            http.get(
                '/api/projects/{project_id}/dataset/media/{media_id}/planes',
                () => new HttpResponse(null, { status: 500 })
            ),
            http.get(
                '/api/projects/{project_id}/dataset/media/{media_id}/ome',
                () => new HttpResponse(null, { status: 500 })
            )
        );

        renderOmeDetails(getMockedOmeImage({ annotation_status: { has_annotations: true, annotated_ome_planes: 1 } }));

        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('Unavailable'));
        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('Unavailable'));
        expect(getValue('Pyramid levels')).toHaveTextContent('Unavailable');
        expect(getValue('Unique labels')).toHaveTextContent('Unavailable');

        mockPlanes([getPlane(0, 'label-1')]);
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(getMockedOmeImageMetadata({ pixel_type: 'uint16' }))
            )
        );
        await user.click(screen.getByRole('button', { name: 'Retry' }));

        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('1'));
        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('uint16'));
        expect(getValue('Unique labels')).toHaveTextContent('1');
        expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
    });

    it('offers to retry when only the OME info fails, without hiding the annotations', async () => {
        server.use(
            http.get(
                '/api/projects/{project_id}/dataset/media/{media_id}/ome',
                () => new HttpResponse(null, { status: 500 })
            )
        );
        mockPlanes([getPlane(0, 'label-1')]);

        renderOmeDetails(getMockedOmeImage({ annotation_status: { has_annotations: true, annotated_ome_planes: 1 } }));

        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('Unavailable'));
        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('1'));
        expect(screen.getByRole('button', { name: 'Retry' })).toBeVisible();
    });

    it('does not retry a stale planes error of an unannotated image', async () => {
        const user = userEvent.setup();
        const queryClient = createQueryClient();
        const failure = () => new HttpResponse<null>(null, { status: 500 });
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/planes', failure),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', failure)
        );
        const annotated = renderOmeDetails(
            getMockedOmeImage({ annotation_status: { has_annotations: true, annotated_ome_planes: 1 } }),
            queryClient
        );
        await waitFor(() => expect(getValue('Annotations')).toHaveTextContent('Unavailable'));
        annotated.unmount();

        const planesRequest = rs.fn();
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/planes', () => {
                planesRequest();
                return failure();
            }),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', failure)
        );
        renderOmeDetails(
            getMockedOmeImage({ annotation_status: { has_annotations: false, annotated_ome_planes: 0 } }),
            queryClient
        );
        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('Unavailable'));

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(getMockedOmeImageMetadata({ pixel_type: 'uint8' }))
            )
        );
        await user.click(screen.getByRole('button', { name: 'Retry' }));

        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('uint8'));
        expect(getValue('Annotations')).toHaveTextContent('0');
        expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
        expect(planesRequest).not.toHaveBeenCalled();
    });

    it('does not request the planes of an unannotated OME image', async () => {
        const planesRequest = rs.fn();
        mockPlanes([], planesRequest);

        renderOmeDetails(getMockedOmeImage({ annotation_status: { has_annotations: false, annotated_ome_planes: 0 } }));

        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('uint16'));
        expect(getValue('Annotations')).toHaveTextContent('0');
        expect(getValue('Unique labels')).toHaveTextContent('0');
        expect(getValue('Annotated planes')).toHaveTextContent('0');
        expect(screen.getByRole('status')).toHaveTextContent('Unannotated');
        expect(planesRequest).not.toHaveBeenCalled();
    });

    it('retries the OME info of an unannotated image without hiding its counts or requesting the planes', async () => {
        const user = userEvent.setup();
        const planesRequest = rs.fn();
        mockPlanes([], planesRequest);
        server.use(
            http.get(
                '/api/projects/{project_id}/dataset/media/{media_id}/ome',
                () => new HttpResponse(null, { status: 500 })
            )
        );

        renderOmeDetails(getMockedOmeImage({ annotation_status: { has_annotations: false, annotated_ome_planes: 0 } }));

        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('Unavailable'));
        expect(getValue('Annotations')).toHaveTextContent('0');
        expect(getValue('Unique labels')).toHaveTextContent('0');

        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () =>
                HttpResponse.json(getMockedOmeImageMetadata({ pixel_type: 'uint8' }))
            )
        );
        await user.click(screen.getByRole('button', { name: 'Retry' }));

        await waitFor(() => expect(getValue('Pixel type')).toHaveTextContent('uint8'));
        expect(getValue('Annotations')).toHaveTextContent('0');
        expect(getValue('Unique labels')).toHaveTextContent('0');
        expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
        expect(planesRequest).not.toHaveBeenCalled();
    });
});
