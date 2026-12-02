// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { MouseEvent, PointerEvent, ReactNode, RefObject, useMemo, useRef, useState } from 'react';

import type { Media } from '@/api/types';
import { ZoomTransform } from '@/components/zoom/zoom-transform';
import { useTranslation } from '@/i18n';
import { Loading } from '@geti-ui/ui';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';
import { useSpinDelay } from 'spin-delay';

import { loadImageQueryOptions } from '../hooks/use-load-image-query.hook';
import { useOmeRenderUrl } from '../ome/use-ome-render-url.hook';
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
    const localRef = useRef<HTMLDivElement | null>(null);
    const resolvedRef = containerRef ?? localRef;

    const { isOme, renderUrl, isLoadingMetadata, hasMetadataError } = useOmeRenderUrl(mediaItem);
    const [omeImageState, setOmeImageState] = useState<{ url: string; status: 'loaded' | 'error' } | null>(null);

    const imageQueryKey = loadImageQueryOptions(projectId, mediaItem).queryKey;
    const isFetchingStandardMedia = useIsFetching({ queryKey: imageQueryKey }) > 0;

    const isOmeLoaded = renderUrl !== null && omeImageState?.url === renderUrl && omeImageState.status === 'loaded';
    const hasOmeImageError = renderUrl !== null && omeImageState?.url === renderUrl && omeImageState.status === 'error';
    const hasOmeError = isOme && (hasMetadataError || hasOmeImageError);
    const isFetchingOme = isOme && (isLoadingMetadata || (renderUrl !== null && !isOmeLoaded && !hasOmeImageError));

    const isFetchingMedia = isOme ? isFetchingOme : isFetchingStandardMedia;
    const isLoadingMedia = useSpinDelay(isFetchingMedia, { delay: 400, minDuration: 200 });
    // The fetch starts in an effect, so "not fetching" alone does not mean the image has loaded
    const isMediaReady = isOme
        ? isOmeLoaded
        : !isFetchingStandardMedia && queryClient.getQueryData(imageQueryKey) !== undefined;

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
                    <MediaImage
                        image={image}
                        mediaItem={mediaItem}
                        onImageLoad={(url) => setOmeImageState({ url, status: 'loaded' })}
                        onImageError={(url) => setOmeImageState({ url, status: 'error' })}
                    />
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
