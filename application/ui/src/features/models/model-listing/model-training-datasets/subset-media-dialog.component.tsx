// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useMemo, useState } from 'react';

import type { DatasetRevisionItem } from '@/api/types';
import { Content, Dialog, Grid } from '@geti-ui/ui';
import { useQuery } from '@tanstack/react-query';
import { usePipeline } from 'hooks/api/pipeline.hook';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import type { AnnotatorMode } from '../../../../modules/annotator/annotator-mode';
import {
    useIsFetchingMediaPredictions,
    useMediaPredictions,
} from '../../../../modules/annotator/api/use-media-predictions';
import {
    SelectedMediaItemProvider,
    useSelectedMediaItem,
} from '../../../../modules/annotator/selected-media-item-provider.component';
import { revisionAnnotationsQueryOptions } from '../../../../modules/annotator/shell/api/use-annotations-query';
import { ReadOnlyAnnotatorProviders } from '../../../../modules/annotator/shell/read-only-annotator-providers.component';
import { ReadOnlyAnnotator } from '../../../../modules/annotator/shell/read-only-annotator.component';
import { getErrorMessage } from '../../../../query-client/query-client';
import { AnnotationLabelsContext } from '../../../../shared/labels';
import { type SelectableModel } from '../../../../shared/selectable-model';
import { datasetRevisionItemToMedia } from './utils';

type SubsetMediaDialogProps = {
    item: DatasetRevisionItem;
    datasetRevisionId: string;
    onClose: () => void;
    selectedModel: SelectableModel | undefined;
    onSelectPreviousMediaItem?: () => void;
    onSelectNextMediaItem?: () => void;
};

const SubsetMediaDialogContent = ({
    item,
    datasetRevisionId,
    selectedModel,
    onClose,
    onSelectPreviousMediaItem,
    onSelectNextMediaItem,
}: SubsetMediaDialogProps) => {
    const [mode, setMode] = useState<AnnotatorMode>('annotation');
    const { mediaItem, image } = useSelectedMediaItem();
    const projectId = useProjectIdentifier();
    const revisionAnnotationsQuery = useQuery(revisionAnnotationsQueryOptions(projectId, datasetRevisionId, item.id));
    const { data: pipeline } = usePipeline();

    const isPredictionMode = mode === 'prediction';

    const { data: predictionsData } = useMediaPredictions({
        mediaId: mediaItem.id,
        selectedModel,
        device: pipeline.device,
        confidenceThreshold: selectedModel?.optimalConfidenceThreshold ?? null,
        range: null,
    });

    const isFetchingPredictions = useIsFetchingMediaPredictions({
        mediaId: mediaItem.id,
        selectedModel,
        device: pipeline.device,
        confidenceThreshold: selectedModel?.optimalConfidenceThreshold ?? null,
        range: null,
    });

    // Inference started in prediction mode keeps running after switching back, it must not block the annotations
    const isLoading = isPredictionMode ? isFetchingPredictions : revisionAnnotationsQuery.isFetching;

    const initialPredictionsDTO = useMemo(
        () => predictionsData?.flatMap((predictionData) => predictionData.prediction) ?? [],
        [predictionsData]
    );

    return (
        <AnnotationLabelsContext value={isPredictionMode ? undefined : revisionAnnotationsQuery.data?.labels}>
            <ReadOnlyAnnotatorProviders
                key={mediaItem.id}
                initialAnnotationsDTO={revisionAnnotationsQuery.data?.annotations ?? []}
                initialPredictionsDTO={initialPredictionsDTO}
                mode={mode}
            >
                <ReadOnlyAnnotator
                    onClose={onClose}
                    onSelectPreviousMediaItem={onSelectPreviousMediaItem}
                    onSelectNextMediaItem={onSelectNextMediaItem}
                    image={image}
                    mediaItem={mediaItem}
                    subset={item.subset}
                    hasAnnotationStatus={false}
                    mode={mode}
                    onModeChange={
                        selectedModel === undefined || 'datasetRevisionId' in mediaItem ? undefined : setMode
                    }
                    isLoading={isLoading}
                />
                {!isPredictionMode && revisionAnnotationsQuery.error && (
                    <div role='alert'>{getErrorMessage(revisionAnnotationsQuery.error)}</div>
                )}
            </ReadOnlyAnnotatorProviders>
        </AnnotationLabelsContext>
    );
};

export const SubsetMediaDialog = (props: SubsetMediaDialogProps) => {
    const mediaItem = datasetRevisionItemToMedia(props.item, props.datasetRevisionId);

    return (
        <Dialog>
            <Content>
                <Grid
                    gap='size-125'
                    width='100%'
                    height='100%'
                    rows='auto 1fr auto'
                    columns={['1fr']}
                    areas={['header', 'canvas', 'bottom']}
                >
                    <SelectedMediaItemProvider key={props.datasetRevisionId} mediaItem={mediaItem}>
                        <SubsetMediaDialogContent {...props} />
                    </SelectedMediaItemProvider>
                </Grid>
            </Content>
        </Dialog>
    );
};
