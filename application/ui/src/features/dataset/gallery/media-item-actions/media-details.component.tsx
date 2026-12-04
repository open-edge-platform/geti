// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import type { Media, OmeImageMetadata } from '@/api/types';
import { formatCompactDuration } from '@/components/media-thumbnail/util';
import { useTranslation } from '@/i18n';
import {
    ActionButton,
    Button,
    ButtonGroup,
    Content,
    Dialog,
    DialogContainer,
    Heading,
    Tooltip,
    TooltipTrigger,
    View,
} from '@geti-ui/ui';
import { InfoOutline } from '@geti-ui/ui/icons';
import { useQuery } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';
import { useNumberFormatter } from 'react-aria';

import {
    omeAllAnnotatedPlanesQueryOptions,
    omeImageInfoQueryOptions,
} from '../../../../modules/annotator/ome/api/use-ome-queries';
import { annotationsQueryOptions } from '../../../../modules/annotator/shell/api/use-annotations-query';
import { useGetVideoFramesAnnotationsQueryOptions } from '../../../../modules/annotator/video-player/api/use-video-frames-annotations';
import { isOmeImage, isVideo } from '../../../../shared/media-item-utils';
import { getThumbnailUrl } from '../../../../shared/media-url.utils';
import { formatBytes } from '../../../../shared/util';
import { getAnnotationCounts } from './media-details.utils';

import classes from './media-details.module.scss';

export const MediaDetailsButton = ({ item }: { item: Media }) => {
    const { t } = useTranslation();
    const [isOpen, setIsOpen] = useState(false);

    return (
        <>
            <TooltipTrigger>
                <ActionButton isQuiet aria-label={'Details'} aria-haspopup='dialog' onPress={() => setIsOpen(true)}>
                    <InfoOutline />
                </ActionButton>
                <Tooltip>{t('dataset.mediaDetails.title')}</Tooltip>
            </TooltipTrigger>

            <DialogContainer onDismiss={() => setIsOpen(false)}>
                {isOpen && <MediaDetails item={item} onClose={() => setIsOpen(false)} />}
            </DialogContainer>
        </>
    );
};

type MediaDetailsProps = {
    item: Media;
    onClose: () => void;
};

const getMediaTypeLabelKey = (item: Media) => {
    if (isVideo(item)) {
        return 'dataset.mediaDetails.video';
    }

    return isOmeImage(item) ? 'dataset.mediaDetails.omeImage' : 'dataset.mediaDetails.image';
};

export const MediaDetails = ({ item, onClose }: MediaDetailsProps) => {
    const { t } = useTranslation();
    const projectId = useProjectIdentifier();
    const number = useNumberFormatter({ maximumFractionDigits: 2 });
    const mediaFileName = `${item.name}.${item.format}`;
    const isVideoItem = isVideo(item);
    const isOmeItem = isOmeImage(item);
    const hasAnnotations = item.annotation_status.has_annotations;
    const annotationsQuery = useQuery({
        ...annotationsQueryOptions(projectId, item),
        enabled: !isVideoItem && !isOmeItem && hasAnnotations,
    });
    const framesQueryOptions = useGetVideoFramesAnnotationsQueryOptions({
        mediaId: item.id,
        startFrameIndex: 0,
        endFrameIndex: isVideoItem ? Math.max(0, item.frame_count - 1) : 0,
    });
    const framesQuery = useQuery({
        ...framesQueryOptions,
        enabled: isVideoItem && hasAnnotations,
    });
    const omePlanesQuery = useQuery({
        ...omeAllAnnotatedPlanesQueryOptions(projectId, item.id),
        enabled: isOmeItem && hasAnnotations,
    });
    const omeInfoQuery = useQuery({ ...omeImageInfoQueryOptions(projectId, item.id), enabled: isOmeItem });
    const query = isVideoItem ? framesQuery : isOmeItem ? omePlanesQuery : annotationsQuery;
    const hasError = hasAnnotations && query.isError;
    // Disabled queries can hold a cached error; retrying them would refetch despite `enabled: false`.
    const failedQueries = [
        ...(hasAnnotations && query.isError ? [query] : []),
        ...(isOmeItem && omeInfoQuery.isError ? [omeInfoQuery] : []),
    ];
    const videoAnnotationGroups = framesQuery.data?.map((frame) => frame.annotation_data) ?? [];
    const omeAnnotationGroups = omePlanesQuery.data?.map((plane) => plane.annotation_data) ?? [];
    const imageAnnotationGroups = annotationsQuery.data ? [annotationsQuery.data] : [];
    const annotationGroups = isVideoItem
        ? videoAnnotationGroups
        : isOmeItem
          ? omeAnnotationGroups
          : imageAnnotationGroups;
    const { annotationCount, labelCount } = getAnnotationCounts(annotationGroups);
    const annotationValue = (value: number) => {
        if (!hasAnnotations) {
            return number.format(0);
        }
        if (query.isPending) {
            return t('common.status.loading');
        }
        if (hasError) {
            return t('common.status.unavailable');
        }
        return number.format(value);
    };
    const omeInfoValue = (getValue: (info: OmeImageMetadata) => string) => {
        if (omeInfoQuery.isError) {
            return t('common.status.unavailable');
        }
        return omeInfoQuery.data === undefined ? t('common.status.loading') : getValue(omeInfoQuery.data);
    };
    const status = t(hasAnnotations ? 'dataset.statistics.annotated' : 'dataset.statistics.unannotated');
    const fields = [
        [t('dataset.mediaDetails.resolution'), `${item.width} × ${item.height} px`],
        [t('dataset.mediaDetails.fileSize'), formatBytes(item.size)],
        [t('dataset.mediaDetails.format'), item.format.toUpperCase()],
        [t('dataset.mediaDetails.type'), t(getMediaTypeLabelKey(item))],
        ...(isVideoItem
            ? [
                  [t('dataset.mediaDetails.frameRate'), `${number.format(item.fps)} FPS`],
                  [t('dataset.mediaDetails.duration'), formatCompactDuration(item.duration)],
                  [t('dataset.mediaDetails.frames'), number.format(item.frame_count)],
                  [
                      t('dataset.mediaDetails.annotatedFrames'),
                      number.format(item.annotation_status.annotated_video_frames),
                  ],
              ]
            : []),
        ...(isOmeItem
            ? [
                  [
                      t('dataset.mediaDetails.dimensions'),
                      `Z: ${number.format(item.size_z)}, C: ${number.format(item.size_c)}, T: ${number.format(item.size_t)}`,
                  ],
                  [t('dataset.mediaDetails.pixelType'), omeInfoValue((info) => info.pixel_type)],
                  [
                      t('dataset.mediaDetails.pyramidLevels'),
                      omeInfoValue((info) => number.format(info.pyramid_levels?.length || 1)),
                  ],
                  [
                      t('dataset.mediaDetails.annotatedPlanes'),
                      number.format(item.annotation_status.annotated_ome_planes),
                  ],
              ]
            : []),
        [t('common.labels.annotations'), annotationValue(annotationCount)],
        [t('dataset.mediaDetails.labels'), annotationValue(labelCount)],
    ];

    return (
        <Dialog size={'L'}>
            <Heading>{t('dataset.mediaDetails.title')}</Heading>
            <Content UNSAFE_className={classes.content}>
                <View UNSAFE_className={classes.layout}>
                    <View UNSAFE_className={classes.preview}>
                        <img src={getThumbnailUrl(projectId, item.id)} alt={item.name} />
                    </View>
                    <View UNSAFE_className={classes.details}>
                        <h3 className={classes.name} title={mediaFileName}>
                            {mediaFileName}
                        </h3>
                        <span className={classes.status} role='status'>
                            {status}
                        </span>
                        <dl className={classes.fields}>
                            {fields.map(([label, value]) => (
                                <div key={label}>
                                    <dt>{label}</dt>
                                    <dd>{value}</dd>
                                </div>
                            ))}
                        </dl>
                    </View>
                </View>
            </Content>
            <ButtonGroup>
                {failedQueries.length > 0 && (
                    <Button
                        variant='secondary'
                        onPress={() => {
                            failedQueries.forEach((failedQuery) => void failedQuery.refetch());
                        }}
                    >
                        {t('dataset.mediaDetails.retry')}
                    </Button>
                )}
                <Button variant='secondary' onPress={onClose}>
                    {t('common.actions.close')}
                </Button>
            </ButtonGroup>
        </Dialog>
    );
};
