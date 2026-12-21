// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import type { DatasetRevisionItem } from '@/api/types';
import { fireEvent, screen, waitFor, waitForElementToBeRemoved } from '@testing-library/react';
import { mockRevisionAnnotations } from 'mocks/mock-dataset-revision';
import { getMockedLabel } from 'mocks/mock-labels';
import { getMockedPipeline } from 'mocks/mock-pipeline';
import { getMockedProject } from 'mocks/mock-project';
import { delay, HttpResponse } from 'msw';
import { render } from 'test-utils/render';

import { http } from '../../../../api/utils';
import { useLoadImageQuery } from '../../../../modules/annotator/hooks/use-load-image-query.hook';
import * as actualLoadImageQuery from '../../../../modules/annotator/hooks/use-load-image-query.hook' with {
    rstest: 'importActual',
};
import { server } from '../../../../msw-node-setup';
import { type SelectableModel } from '../../../../shared/selectable-model';
import { SubsetMediaDialog } from './subset-media-dialog.component';
import { datasetRevisionItemToMedia } from './utils';

const MEDIA_SIZE = 100;

rs.mock('../../../../modules/annotator/hooks/use-load-image-query.hook', () => {
    return {
        ...actualLoadImageQuery,
        useLoadImageQuery: rs.fn(() => ({
            data: new ImageData(new Uint8ClampedArray(4 * MEDIA_SIZE * MEDIA_SIZE), MEDIA_SIZE, MEDIA_SIZE),
            isSuccess: true,
            isPlaceholderData: false,
        })),
    };
});

const label = getMockedLabel({ id: 'label-1' });

const item: DatasetRevisionItem = {
    id: 'media-1',
    format: 'jpg',
    width: MEDIA_SIZE,
    height: MEDIA_SIZE,
    subset: 'training',
};

const selectableModel: SelectableModel = {
    modelId: 'model-1',
    modelVariantId: 'variant-1',
    name: 'Model [FP16]',
    optimalConfidenceThreshold: 0.65,
};

const PREDICTION_DELAY_MS = 500;
const ANNOTATIONS_DELAY_MS = 500;

const dialog = (revisionId: string, selectedModel?: SelectableModel) => (
    <SubsetMediaDialog
        item={item}
        datasetRevisionId={revisionId}
        onClose={rs.fn()}
        selectedModel={selectedModel}
        onSelectNextMediaItem={rs.fn()}
    />
);

const renderApp = ({ selectedModel }: { selectedModel?: SelectableModel } = { selectedModel: selectableModel }) =>
    render(dialog('revision-1', selectedModel));

describe('SubsetMediaDialog', () => {
    const requestPredictions = rs.fn();

    beforeEach(() => {
        requestPredictions.mockClear();
        server.use(
            http.get('/api/projects/{project_id}', () =>
                HttpResponse.json(
                    getMockedProject({ task: { task_type: 'detection', exclusive_labels: true, labels: [label] } })
                )
            ),
            http.get('/api/projects/{project_id}/pipeline', () => HttpResponse.json(getMockedPipeline())),
            mockRevisionAnnotations({ type: 'rectangle', x: 10, y: 10, width: 20, height: 20 }, ANNOTATIONS_DELAY_MS),
            http.post('/api/projects/{project_id}/dataset/media:predict', async () => {
                requestPredictions();
                await delay(PREDICTION_DELAY_MS);

                return HttpResponse.json({
                    predictions: [
                        {
                            media: { id: item.id },
                            prediction: [
                                {
                                    shape: { type: 'rectangle', x: 0, y: 0, width: 50, height: 50 },
                                    labels: [{ id: label.id }],
                                    confidences: [0.9],
                                },
                            ],
                        },
                    ],
                });
            })
        );
    });

    it('loads the new revision when the item ID is unchanged', async () => {
        const Viewer = () => {
            const [revisionId, setRevisionId] = useState('revision-1');

            return (
                <>
                    <button onClick={() => setRevisionId('revision-2')}>Switch revision</button>
                    {dialog(revisionId)}
                </>
            );
        };

        render(<Viewer />);
        await screen.findByRole('button', { name: 'Close' });
        expect(useLoadImageQuery).toHaveBeenLastCalledWith(
            expect.objectContaining({ datasetRevisionId: 'revision-1' })
        );
        fireEvent.click(screen.getByText('Switch revision'));
        await waitFor(() =>
            expect(useLoadImageQuery).toHaveBeenLastCalledWith(
                expect.objectContaining({ datasetRevisionId: 'revision-2' })
            )
        );
    });

    it('caches the same item separately across revisions', () => {
        const first = datasetRevisionItemToMedia(item, 'revision-1');
        const second = datasetRevisionItemToMedia(item, 'revision-2');

        expect(actualLoadImageQuery.loadImageQueryOptions('p1', first).queryKey).not.toEqual(
            actualLoadImageQuery.loadImageQueryOptions('p1', second).queryKey
        );
    });

    it('loads saved annotations before requesting predictions in prediction mode', async () => {
        renderApp();

        expect(await screen.findByRole('button', { name: 'Close' })).toBeInTheDocument();

        await waitForElementToBeRemoved(screen.getByRole('progressbar'), {
            timeout: 2 * (ANNOTATIONS_DELAY_MS + PREDICTION_DELAY_MS),
        });
        expect(await screen.findByLabelText('label Training label')).toBeInTheDocument();
        expect(requestPredictions).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole('button', { name: 'Prediction' }));

        expect(await screen.findByLabelText('label label-1')).toBeInTheDocument();
        expect(requestPredictions).toHaveBeenCalledTimes(1);
    });

    it('hides the annotation/prediction toggle when the model cannot run inference', async () => {
        renderApp({ selectedModel: undefined });

        expect(await screen.findByRole('button', { name: 'Close' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Prediction' })).not.toBeInTheDocument();
    });

    it('shows No object for a detection item with empty annotations and saved revision labels', async () => {
        server.use(
            http.get(
                '/api/projects/{project_id}/dataset_revisions/{dataset_revision_id}/items/{dataset_item_id}/annotations',
                () => HttpResponse.json({ labels: [getMockedLabel({ id: 'saved-label' })], annotations: [] })
            )
        );

        renderApp({ selectedModel: undefined });

        expect(await screen.findByLabelText('label No object')).toBeInTheDocument();
    });
});
