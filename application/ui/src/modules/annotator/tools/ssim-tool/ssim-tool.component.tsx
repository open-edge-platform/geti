// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect } from 'react';

import type { MediaOmeImage, MediaOmePlane } from '@/api/types';
import { toast } from '@/components/toast/toast.component';
import { useZoom } from '@/components/zoom/zoom.provider';
import { useTranslation } from '@/i18n';
import { skipToken, useQuery } from '@tanstack/react-query';

import { isOme } from '../../../../shared/media-item-utils';
import { useAnnotations } from '../../annotation-document-provider.component';
import { getFormattedPoints } from '../../annotations/utils';
import { useAnnotatorLabels } from '../../annotator-labels-provider.component';
import { useOmeRenderUrl } from '../../ome/use-ome-render-url.hook';
import { useSelectedMediaItem } from '../../selected-media-item-provider.component';
import { Rectangle } from '../../shapes/rectangle.component';
import { DEFAULT_ANNOTATION_STYLES } from '../../utils';
import { DrawingBox } from '../drawing-box-tool/drawing-box.component';
import { ToolLoading } from '../tool-loading.component';
import { loadImageData } from '../utils';
import { useSSIMState } from './ssim-state-provider.component';

import classes from './ssim-tool.module.scss';

const SSIMToolContent = ({ imageData }: { imageData: ImageData | undefined }) => {
    const { t } = useTranslation();
    const { scale: zoom } = useZoom();
    const { roi, mediaItem } = useSelectedMediaItem();
    const { annotations } = useAnnotations();
    const { selectedLabel } = useAnnotatorLabels();
    const { runSSIM, toolState, isProcessing, isLoading, isError, error, autoMergeDuplicates } = useSSIMState();

    useEffect(() => {
        if (!isError) {
            return;
        }

        toast({
            id: 'ssim-tool-error',
            type: 'error',
            message: t('annotator.tools.ssim.error', {
                message: error?.message ?? t('annotator.tools.autoSegmentation.unknownError'),
            }),
        });
    }, [isError, error, t]);

    if (isLoading) {
        return <ToolLoading message={t('annotator.tools.ssim.loading')} />;
    }

    return (
        <>
            <svg
                aria-label='ssim preview'
                viewBox={`0 0 ${mediaItem.width} ${mediaItem.height}`}
                style={{ position: 'absolute', inset: 0, pointerEvents: 'none', overflow: 'visible' }}
            >
                {toolState.shapes.map((shape, index) => {
                    const isTemplate = index === 0;
                    const className = isTemplate ? classes.sourceArea : '';
                    const ariaLabel = isTemplate ? 'template' : 'prediction';

                    if (shape.type === 'rectangle') {
                        return (
                            <Rectangle
                                key={`ssim-${index}`}
                                rect={shape}
                                ariaLabel={ariaLabel}
                                styles={{ ...DEFAULT_ANNOTATION_STYLES, role: 'application', className }}
                            />
                        );
                    }

                    if (shape.type === 'polygon') {
                        return (
                            <polygon
                                key={`ssim-${index}`}
                                points={getFormattedPoints(shape.points)}
                                aria-label={ariaLabel}
                                className={className}
                                role='application'
                                fill={'var(--annotation-fill)'}
                                fillOpacity={'var(--annotation-fill-opacity)'}
                                stroke={'var(--annotation-stroke)'}
                                strokeLinecap={'round'}
                                strokeWidth={'calc(3px / var(--zoom-scale))'}
                                strokeOpacity={'var(--annotation-border-opacity, 1)'}
                            />
                        );
                    }

                    return null;
                })}
            </svg>

            <DrawingBox
                roi={roi}
                zoom={zoom}
                selectedLabel={selectedLabel}
                // A second run would overwrite the in-flight one's results before they are added.
                isDisabled={isProcessing || imageData === undefined}
                onComplete={(shapes) => {
                    const [template] = shapes;

                    if (template === undefined || imageData === undefined) {
                        return [];
                    }

                    runSSIM({
                        imageData,
                        roi,
                        template,
                        existingAnnotations: annotations.map((annotation) => annotation.shape),
                        autoMergeDuplicates,
                    });

                    return [];
                }}
            />
        </>
    );
};

// OME planes skip full-resolution client rasterization; load the active `/render` composite on demand for SSIM.
const OmeSSIMTool = ({ mediaItem }: { mediaItem: MediaOmeImage | MediaOmePlane }) => {
    const { renderUrl } = useOmeRenderUrl(mediaItem);
    const { data: imageData } = useQuery({
        queryKey: ['omeRenderImageData', renderUrl],
        queryFn: renderUrl !== null ? ({ signal }) => loadImageData(renderUrl, signal) : skipToken,
        staleTime: Infinity,
        // Drop the RGBA buffer as soon as the user switches planes/channels or leaves SSIM.
        gcTime: 0,
        retry: 0,
    });

    return <SSIMToolContent imageData={imageData} />;
};

export const SSIMTool = () => {
    const { image, mediaItem } = useSelectedMediaItem();

    return isOme(mediaItem) ? <OmeSSIMTool mediaItem={mediaItem} /> : <SSIMToolContent imageData={image} />;
};
