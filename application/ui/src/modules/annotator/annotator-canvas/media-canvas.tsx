// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { MouseEvent, PointerEvent, ReactNode, RefObject, useMemo, useRef } from 'react';

import type { Media } from '@/api/types';
import { ZoomTransform } from '@/components/zoom/zoom-transform';
import { useTranslation } from '@/i18n';
import { Loading } from '@geti-ui/ui';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';
import { useSpinDelay } from 'spin-delay';

import { isOmeImage, isOmePlane } from '../../../shared/media-item-utils';
import { loadImageQueryOptions } from '../hooks/use-load-image-query.hook';
import { useOmeContext } from '../ome/ome-provider.component';
import { MediaImage } from './media-image.component';

import classes from './annotator-canvas.module.scss';

type MediaCanvasProps = {
    mediaItem: Media;
    image: ImageData;
    containerRef?: RefObject<HTMLDivElement | null>;
    onPointerMove?: (event: PointerEvent<HTMLDivElement>) => void;
    className?: string;
    isLoadingOverlay?: boolean;
    children?: ReactNode;
};

export const MediaCanvas = ({
    mediaItem,
    image,
    containerRef,
    onPointerMove,
    className,
    isLoadingOverlay = false,
    children,
}: MediaCanvasProps) => {
    const { t } = useTranslation();
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();
    const omeContext = useOmeContext();
    const localRef = useRef<HTMLDivElement | null>(null);
    const resolvedRef = containerRef ?? localRef;

    const isOme = isOmePlane(mediaItem) || isOmeImage(mediaItem);
    const imageQueryKey = loadImageQueryOptions(projectId, mediaItem).queryKey;
    const isFetchingStandardMedia = useIsFetching({ queryKey: imageQueryKey }) > 0;
    const isFetchingMedia = isOme ? (omeContext?.isFetchingRender ?? false) : isFetchingStandardMedia;
    const isLoadingMedia = useSpinDelay(isFetchingMedia, { delay: 400, minDuration: 200 });
    // The fetch starts in an effect, so "not fetching" alone does not mean the image has loaded
    const isMediaReady = isOme
        ? omeContext === null || (!omeContext.isFetchingRender && omeContext.renderBlob !== undefined)
        : !isFetchingStandardMedia && queryClient.getQueryData(imageQueryKey) !== undefined;
    const hasOmeError = isOme && omeContext?.hasError === true;

    // A new object would make the zoom refit on every render, discarding the user's pan and zoom
    const size = useMemo(
        () => ({ width: mediaItem.width, height: mediaItem.height }),
        [mediaItem.width, mediaItem.height]
    );

    return (
        <div
            style={{ position: 'relative', height: '100%', width: '100%' }}
            data-testid={'media-canvas'}
            aria-busy={!isMediaReady}
        >
            <ZoomTransform target={size}>
                <div
                    ref={resolvedRef}
                    style={{ position: 'relative', height: '100%', width: '100%' }}
                    onContextMenu={(event: MouseEvent): void => event.preventDefault()}
                    onPointerMove={onPointerMove}
                    className={className}
                >
                    <MediaImage image={image} mediaItem={mediaItem} />
                    {children}
                </div>
            </ZoomTransform>

            {/* Rendered outside the zoom transform so it is not scaled along with the media */}
            {(isLoadingMedia || isLoadingOverlay) && (
                <Loading
                    mode={'overlay'}
                    style={{ backgroundColor: 'rgba(0, 0, 0, 0.5)' }}
                    aria-label={'Media canvas loading'}
                />
            )}
            {hasOmeError && !isLoadingMedia && (
                <div role='alert' className={classes.errorOverlay}>
                    {t('annotator.ome.loadError')}
                </div>
            )}
        </div>
    );
};
