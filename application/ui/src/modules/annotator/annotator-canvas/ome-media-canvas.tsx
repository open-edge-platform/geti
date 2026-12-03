// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { PointerEvent, ReactNode, RefObject, useState } from 'react';

import type { MediaOmeImage, MediaOmePlane } from '@/api/types';
import { useTranslation } from '@/i18n';

import { useOmeRenderUrl } from '../ome/use-ome-render-url.hook';
import { MediaCanvasLayout } from './media-canvas-layout';

import classes from './annotator-canvas.module.scss';

type OmeMediaImageProps = {
    mediaItem: MediaOmeImage | MediaOmePlane;
    renderUrl: string | null;
    onLoad: (url: string) => void;
    onError: (url: string) => void;
};

// OME planes are rendered server-side at a safe pyramid level / max_size and stretched to full media dimensions
// so annotations and predictions align 1:1 without rasterising full-resolution ImageData.
const OmeMediaImage = ({ mediaItem, renderUrl, onLoad, onError }: OmeMediaImageProps) => {
    if (renderUrl === null) {
        return <div style={{ width: mediaItem.width, height: mediaItem.height }} />;
    }

    return (
        <img
            key={mediaItem.id}
            src={renderUrl}
            width={mediaItem.width}
            height={mediaItem.height}
            crossOrigin='anonymous'
            className={classes.image}
            alt=''
            onLoad={() => onLoad(renderUrl)}
            onError={() => onError(renderUrl)}
        />
    );
};

type OmeMediaCanvasProps = {
    mediaItem: MediaOmeImage | MediaOmePlane;
    containerRef?: RefObject<HTMLDivElement | null>;
    onPointerMove?: (event: PointerEvent<HTMLDivElement>) => void;
    className?: string;
    isLoadingOverlay?: boolean;
    children?: ReactNode;
};

export const OmeMediaCanvas = ({
    mediaItem,
    containerRef,
    onPointerMove,
    className,
    isLoadingOverlay = false,
    children,
}: OmeMediaCanvasProps) => {
    const { t } = useTranslation();
    const { renderUrl, isLoadingMetadata, hasMetadataError } = useOmeRenderUrl(mediaItem);
    const [imageState, setImageState] = useState<{ url: string; status: 'loaded' | 'error' } | null>(null);

    const isLoaded = renderUrl !== null && imageState?.url === renderUrl && imageState.status === 'loaded';
    const hasImageError = renderUrl !== null && imageState?.url === renderUrl && imageState.status === 'error';
    const hasError = hasMetadataError || hasImageError;
    const isFetchingMedia = isLoadingMetadata || (renderUrl !== null && !isLoaded && !hasImageError);

    return (
        <MediaCanvasLayout
            width={mediaItem.width}
            height={mediaItem.height}
            containerRef={containerRef}
            onPointerMove={onPointerMove}
            className={className}
            isFetchingMedia={isFetchingMedia}
            isMediaReady={isLoaded}
            isLoadingOverlay={isLoadingOverlay}
            errorMessage={hasError ? t('annotator.ome.loadError') : undefined}
        >
            <OmeMediaImage
                mediaItem={mediaItem}
                renderUrl={renderUrl}
                onLoad={(url) => setImageState({ url, status: 'loaded' })}
                onError={(url) => setImageState({ url, status: 'error' })}
            />
            {children}
        </MediaCanvasLayout>
    );
};
