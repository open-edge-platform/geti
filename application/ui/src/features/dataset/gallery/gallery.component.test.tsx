// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { ReactNode, useState } from 'react';

import type { Media } from '@/api/types';
import * as actualUi from '@geti-ui/ui' with { rstest: 'importActual' };
import { ViewModes } from '@geti-ui/ui';
import { act, fireEvent, screen, waitFor, waitForElementToBeRemoved, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { getMockedMediaImage, getMockedOmeImage, getMockedVideo } from 'mocks/mock-media';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../api/utils';
import { server } from '../../../msw-node-setup';
import * as mediaUrlUtils from '../../../shared/media-url.utils';
import { MediaUploadProvider } from '../providers/media-upload-provider.component';
import { SelectedDataProvider, useSelectedData } from '../providers/selected-data-provider.component';
import { Gallery } from './gallery.component';

const uploadMediaMock = rs.fn();
const onSelectedMediaItemChangeMock = rs.fn();

let dropFiles: (files: File[]) => void = () => {};

rs.mock('../../../shared/drop-zone.utils', () => ({
    getFilesFromDropEvent: ({ files }: { files: File[] }) => Promise.resolve(files),
}));

rs.mock('@geti-ui/ui', () => {
    return {
        ...actualUi,
        // Virtualized items are laid out from measurements jsdom does not provide, so they never render
        Virtualizer: ({ children }: { children: ReactNode }) => <>{children}</>,
        AriaDropZone: ({
            children,
            onDrop,
        }: {
            children: ReactNode | ((state: { isDropTarget: boolean }) => ReactNode);
            onDrop?: (event: { files: File[] }) => void;
        }) => {
            dropFiles = (files) => onDrop?.({ files });
            return <>{typeof children === 'function' ? children({ isDropTarget: false }) : children}</>;
        },
    };
});

rs.mock('../api/use-media-upload', () => ({
    useMediaUpload: () => ({
        uploadMedia: uploadMediaMock,
    }),
}));

rs.mock('./hooks/use-select-dataset-item.hook', () => ({
    useSelectDatasetItem: () => ({
        selectedMediaItem: null,
        onSelectedMediaItemChange: onSelectedMediaItemChangeMock,
    }),
}));

rs.mock('hooks/use-project-identifier.hook', () => ({
    useProjectIdentifier: () => 'project-123',
}));

describe('Gallery drag-and-drop upload', () => {
    const renderGallery = async () => {
        server.use(
            http.get('/api/projects/{project_id}', () => {
                return HttpResponse.json(getMockedProject({ id: 'project-123' }));
            })
        );

        render(
            <MediaUploadProvider>
                <SelectedDataProvider>
                    <Gallery
                        items={[]}
                        viewMode={ViewModes.LARGE}
                        isPending={false}
                        hasActiveFilter={false}
                        isFetchingNextPage={false}
                        fetchNextPage={rs.fn()}
                    />
                </SelectedDataProvider>
            </MediaUploadProvider>
        );

        await waitForElementToBeRemoved(() => screen.queryByRole('progressbar'));
    };

    beforeEach(() => {
        uploadMediaMock.mockReset();
    });

    it('uploads supported files without showing an error toast', async () => {
        await renderGallery();

        dropFiles([
            new File([''], 'photo.png', { type: 'image/png' }),
            new File([''], 'clip.mp4', { type: 'video/mp4' }),
        ]);

        await waitFor(() => expect(uploadMediaMock).toHaveBeenCalledTimes(1));
        expect(uploadMediaMock.mock.calls[0][0].map((f: File) => f.name)).toEqual(['photo.png', 'clip.mp4']);
        expect(screen.queryByLabelText('toast')).not.toBeInTheDocument();
    });
});

describe('Gallery annotation status', () => {
    it('shows whether each media is annotated, a video being annotated if any of its frames is', async () => {
        server.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(getMockedProject({ id: 'project-123' })))
        );

        render(
            <MediaUploadProvider>
                <SelectedDataProvider>
                    <Gallery
                        items={[
                            getMockedMediaImage({ id: 'image-1', annotation_status: { has_annotations: true } }),
                            getMockedMediaImage({ id: 'image-2', annotation_status: { has_annotations: false } }),
                            getMockedVideo({
                                id: 'video-1',
                                annotation_status: { has_annotations: true, annotated_video_frames: 2 },
                            }),
                            getMockedVideo({
                                id: 'video-2',
                                annotation_status: { has_annotations: false, annotated_video_frames: 0 },
                            }),
                        ]}
                        viewMode={ViewModes.LARGE}
                        isPending={false}
                        hasActiveFilter={false}
                        isFetchingNextPage={false}
                        fetchNextPage={rs.fn()}
                    />
                </SelectedDataProvider>
            </MediaUploadProvider>
        );

        await waitForElementToBeRemoved(() => screen.queryByRole('progressbar'));

        const statuses = screen.getAllByRole('option').map((option) =>
            within(option)
                .getByRole('img', { name: /annotated/i })
                .getAttribute('aria-label')
        );

        expect(statuses).toEqual(['Annotated', 'Not annotated', 'Annotated', 'Not annotated']);
    });
});

describe('Gallery item deletion and selection', () => {
    const item = getMockedMediaImage({ id: 'item-1' });

    const GalleryWithSelectionCount = ({ items }: { items: Media[] }) => {
        const { selectedKeys } = useSelectedData();
        const count = selectedKeys instanceof Set ? selectedKeys.size : 0;

        return (
            <>
                {count > 0 && <p>{count} selected</p>}
                <Gallery
                    items={items}
                    viewMode={ViewModes.LARGE}
                    isPending={false}
                    hasActiveFilter={false}
                    isFetchingNextPage={false}
                    fetchNextPage={rs.fn()}
                />
            </>
        );
    };

    const renderGalleryWithItems = async (items: Media[]) => {
        server.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(getMockedProject({ id: 'project-123' }))),
            http.delete('/api/projects/{project_id}/dataset/media', () => new HttpResponse(null, { status: 204 }))
        );

        render(
            <MediaUploadProvider>
                <SelectedDataProvider>
                    <GalleryWithSelectionCount items={items} />
                </SelectedDataProvider>
            </MediaUploadProvider>
        );

        await waitForElementToBeRemoved(() => screen.queryByRole('progressbar'));
    };

    it.each(
        [
            getMockedMediaImage({ annotation_status: { has_annotations: false } }),
            getMockedMediaImage({ annotation_status: { has_annotations: true } }),
            getMockedVideo({ annotation_status: { has_annotations: false, annotated_video_frames: 0 } }),
            getMockedVideo({ annotation_status: { has_annotations: true, annotated_video_frames: 1 } }),
            getMockedOmeImage({ annotation_status: { has_annotations: false, annotated_ome_planes: 0 } }),
            getMockedOmeImage({ annotation_status: { has_annotations: true, annotated_ome_planes: 1 } }),
        ].map((media) => ({ media, type: media.type, hasAnnotations: media.annotation_status.has_annotations }))
    )('opens Details from the info button for $type with has_annotations=$hasAnnotations', async ({ media }) => {
        const downloadUrlSpy = rs.spyOn(mediaUrlUtils, 'getMediaDownloadUrl');
        const request = rs.fn();
        server.use(
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/annotations', () => {
                request();
                return HttpResponse.json({ annotations: [], user_reviewed: true, subset: 'unassigned' });
            }),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/frames', () => {
                request();
                return HttpResponse.json([]);
            }),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/planes', () => {
                request();
                return HttpResponse.json({ items: [], pagination: { limit: 100, offset: 0, total: 0, count: 0 } });
            })
        );
        const user = userEvent.setup();
        await renderGalleryWithItems([media]);

        expect(request).not.toHaveBeenCalled();
        const detailsButton = screen.getByRole('button', { name: 'Details' });
        expect(detailsButton).toHaveAttribute('aria-haspopup', 'dialog');
        act(() => screen.getByRole('option').focus());
        act(() => detailsButton.focus());
        expect(detailsButton).toHaveFocus();
        const listCallsBeforeDetails = downloadUrlSpy.mock.calls.length;
        expect(listCallsBeforeDetails).toBeGreaterThan(0);
        await user.keyboard('{Enter}');

        const dialog = await screen.findByRole('dialog', { name: 'Details' });
        expect(downloadUrlSpy).toHaveBeenCalledTimes(listCallsBeforeDetails);
        expect(within(dialog).getByRole('heading', { name: `${media.name}.${media.format}`, level: 3 })).toBeVisible();
        if (media.annotation_status.has_annotations) {
            await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
        } else {
            expect(request).not.toHaveBeenCalled();
        }
        await user.click(within(dialog).getByRole('button', { name: 'Close' }));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(screen.queryByText(/\d+ selected/)).not.toBeInTheDocument();
        expect(downloadUrlSpy).toHaveBeenCalledTimes(listCallsBeforeDetails);
        downloadUrlSpy.mockRestore();
    });

    it('offers only Annotate, Download and Delete in the actions menu', async () => {
        const user = userEvent.setup();
        await renderGalleryWithItems([item]);

        await user.click(screen.getByRole('button', { name: 'Media actions' }));
        expect((await screen.findAllByRole('menuitem')).map((menuItem) => menuItem.textContent)).toEqual([
            'Annotate',
            'Download',
            'Delete',
        ]);
    });

    it('shows the OME badge on OME images only', async () => {
        await renderGalleryWithItems([
            getMockedOmeImage({ id: 'ome-1' }),
            getMockedMediaImage({ id: 'image-1' }),
            getMockedVideo({ id: 'video-1' }),
        ]);

        const [omeOption, imageOption, videoOption] = screen.getAllByRole('option');

        expect(within(omeOption).getByText('OME')).toBeVisible();
        expect(within(imageOption).queryByText('OME')).not.toBeInTheDocument();
        expect(within(videoOption).queryByText('OME')).not.toBeInTheDocument();
    });

    it('offers only Annotate and Delete in the actions menu of an OME image', async () => {
        const user = userEvent.setup();
        await renderGalleryWithItems([getMockedOmeImage()]);

        await user.click(screen.getByRole('button', { name: 'Media actions' }));
        expect((await screen.findAllByRole('menuitem')).map((menuItem) => menuItem.textContent)).toEqual([
            'Annotate',
            'Delete',
        ]);
    });

    it('closes Details when its gallery card unmounts', async () => {
        server.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(getMockedProject({ id: 'project-123' }))),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/annotations', () =>
                HttpResponse.json({ annotations: [], user_reviewed: true, subset: 'unassigned' })
            )
        );
        const GalleryWithChangingItems = () => {
            const [items, setItems] = useState([item]);

            return (
                <>
                    <button
                        onClick={() => setItems([getMockedMediaImage({ id: 'another-item', name: 'replacement' })])}
                    >
                        Replace gallery items
                    </button>
                    <MediaUploadProvider>
                        <SelectedDataProvider>
                            <GalleryWithSelectionCount items={items} />
                        </SelectedDataProvider>
                    </MediaUploadProvider>
                </>
            );
        };
        const user = userEvent.setup();
        render(<GalleryWithChangingItems />);
        await waitForElementToBeRemoved(() => screen.queryByRole('progressbar'));
        const originalCard = screen.getByRole('option');
        const replaceItemsButton = screen.getByRole('button', { name: 'Replace gallery items' });

        await user.click(screen.getByRole('button', { name: 'Details' }));
        await screen.findByRole('dialog', { name: 'Details' });

        fireEvent.click(replaceItemsButton);

        expect(originalCard).not.toBeInTheDocument();
        expect(screen.getByLabelText('Selection state of media item another-item')).toBeInTheDocument();
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    });

    it('does not show a selected count after deleting a non-selected item', async () => {
        const user = userEvent.setup();
        await renderGalleryWithItems([item]);

        expect(screen.queryByText(/\d+ selected/)).not.toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Media actions' }));
        await user.click(await screen.findByRole('menuitem', { name: 'Delete' }));
        await user.click(await screen.findByRole('button', { name: 'Confirm' }));
        await screen.findByText('1 item deleted successfully');

        expect(screen.queryByText(/\d+ selected/)).not.toBeInTheDocument();
    });

    it('removes the deleted item from the selected count', async () => {
        const user = userEvent.setup();
        await renderGalleryWithItems([item]);

        await user.click(screen.getAllByRole('option')[0]);
        expect(screen.getByText('1 selected')).toBeInTheDocument();

        await user.click(screen.getByRole('button', { name: 'Media actions' }));
        await user.click(await screen.findByRole('menuitem', { name: 'Delete' }));
        await user.click(await screen.findByRole('button', { name: 'Confirm' }));
        await screen.findByText('1 item deleted successfully');

        expect(screen.queryByText(/\d+ selected/)).not.toBeInTheDocument();
    });

    describe('multi selection', () => {
        const items = ['item-1', 'item-2', 'item-3', 'item-4'].map((id) => getMockedMediaImage({ id }));

        const getItem = (index: number) => screen.getAllByRole('option')[index];

        const getCheckbox = (id: string) =>
            screen.getByRole('checkbox', { name: `Selection state of media item ${id}` });

        const getCheckboxContainer = (id: string) => {
            const container = getCheckbox(id).closest('[data-floating-container]');

            if (container === null) {
                throw new Error(`Could not find the container wrapping the checkbox of ${id}`);
            }

            return container;
        };

        const clickWithModifier = async (
            user: ReturnType<typeof userEvent.setup>,
            modifier: 'Shift' | 'Control',
            index: number
        ) => {
            await user.keyboard(`{${modifier}>}`);
            await user.click(getItem(index));
            await user.keyboard(`{/${modifier}}`);
        };

        it('selects an item by clicking anywhere on it', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            await user.click(getItem(0));

            expect(screen.getByText('1 selected')).toBeInTheDocument();
            expect(getCheckbox('item-1')).toBeChecked();
        });

        it('replaces the selection when clicking another item without a modifier', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            await user.click(getItem(0));
            await user.click(getItem(2));

            expect(screen.getByText('1 selected')).toBeInTheDocument();
            expect(getCheckbox('item-1')).not.toBeChecked();
            expect(getCheckbox('item-3')).toBeChecked();
        });

        it('deselects the item when clicking it again', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            await user.click(getItem(0));
            await user.click(getItem(0));

            expect(screen.queryByText(/\d+ selected/)).not.toBeInTheDocument();
            expect(getCheckbox('item-1')).not.toBeChecked();
        });

        it('adds an item to the selection when clicking with the ctrl key', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            await user.click(getItem(0));
            await clickWithModifier(user, 'Control', 2);

            expect(screen.getByText('2 selected')).toBeInTheDocument();
            expect(getCheckbox('item-1')).toBeChecked();
            expect(getCheckbox('item-3')).toBeChecked();
        });

        it('selects every item between the previously selected item and the shift clicked one', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            await user.click(getItem(1));
            await clickWithModifier(user, 'Shift', 3);

            expect(screen.getByText('3 selected')).toBeInTheDocument();
            expect(getCheckbox('item-1')).not.toBeChecked();
            expect(getCheckbox('item-2')).toBeChecked();
            expect(getCheckbox('item-3')).toBeChecked();
            expect(getCheckbox('item-4')).toBeChecked();
        });

        it('selects the range when shift clicking an item above the previously selected one', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            await user.click(getItem(2));
            await clickWithModifier(user, 'Shift', 0);

            expect(screen.getByText('3 selected')).toBeInTheDocument();
            expect(getCheckbox('item-4')).not.toBeChecked();
        });

        it('replaces the selection when clicking on the checkbox overlay of another item', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems(items);

            // The checkbox itself ignores pointer events, so a click lands on the item behind it
            await user.click(getCheckboxContainer('item-1'));
            await user.click(getCheckboxContainer('item-3'));

            expect(screen.getByText('1 selected')).toBeInTheDocument();
            expect(getCheckbox('item-1')).not.toBeChecked();
            expect(getCheckbox('item-3')).toBeChecked();
        });

        it('does not select an item when using its actions menu', async () => {
            const user = userEvent.setup();
            await renderGalleryWithItems([item]);

            await user.click(screen.getByRole('button', { name: 'Media actions' }));

            expect(await screen.findByRole('menuitem', { name: 'Delete' })).toBeInTheDocument();
            expect(screen.queryByText(/\d+ selected/)).not.toBeInTheDocument();
        });
    });
});
