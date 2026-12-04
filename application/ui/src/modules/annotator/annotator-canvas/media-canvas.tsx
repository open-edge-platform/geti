// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { PointerEvent, ReactNode, RefObject } from 'react';

import type { Media } from '@/api/types';
import { useIsFetching, useQueryClient } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { isOme, type NonOmeMedia } from '../../../shared/media-item-utils';
import { loadImageQueryOptions } from '../hooks/use-load-image-query.hook';
import { MediaCanvasLayout } from './media-canvas-layout';
import { MediaImage } from './media-image.component';
import { OmeMediaCanvas } from './ome-media-canvas';

type MediaCanvasProps = {
    mediaItem: Media;
    image: ImageData;
    containerRef?: RefObject<HTMLDivElement | null>;
    onPointerMove?: (event: PointerEvent<HTMLDivElement>) => void;
    className?: string;
    isLoadingOverlay?: boolean;
    children?: ReactNode;
};

const StandardMediaCanvas = ({
    mediaItem,
    image,
    containerRef,
    onPointerMove,
    className,
    isLoadingOverlay = false,
    children,
}: MediaCanvasProps & { mediaItem: NonOmeMedia }) => {
    const projectId = useProjectIdentifier();
    const queryClient = useQueryClient();

    const imageQueryKey = loadImageQueryOptions(projectId, mediaItem).queryKey;
    const isFetchingMedia = useIsFetching({ queryKey: imageQueryKey }) > 0;
    // The fetch starts in an effect, so "not fetching" alone does not mean the image has loaded
    const isMediaReady = !isFetchingMedia && queryClient.getQueryData(imageQueryKey) !== undefined;

    return (
        <MediaCanvasLayout
            width={mediaItem.width}
            height={mediaItem.height}
            containerRef={containerRef}
            onPointerMove={onPointerMove}
            className={className}
            isFetchingMedia={isFetchingMedia}
            isMediaReady={isMediaReady}
            isLoadingOverlay={isLoadingOverlay}
        >
            <MediaImage image={image} mediaItem={mediaItem} />
            {children}
        </MediaCanvasLayout>
    );
};

export const MediaCanvas = ({ mediaItem, image, ...canvasProps }: MediaCanvasProps) => {
    if (isOme(mediaItem)) {
        return <OmeMediaCanvas {...canvasProps} mediaItem={mediaItem} />;
    }

    return <StandardMediaCanvas {...canvasProps} mediaItem={mediaItem} image={image} />;
};
