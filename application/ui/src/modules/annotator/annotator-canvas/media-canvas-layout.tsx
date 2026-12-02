// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { MouseEvent, PointerEvent, ReactNode, RefObject, useMemo, useRef } from 'react';

import { ZoomTransform } from '@/components/zoom/zoom-transform';
import { Loading } from '@geti-ui/ui';
import { useSpinDelay } from 'spin-delay';

import classes from './annotator-canvas.module.scss';

type MediaCanvasLayoutProps = {
    width: number;
    height: number;
    containerRef?: RefObject<HTMLDivElement | null>;
    onPointerMove?: (event: PointerEvent<HTMLDivElement>) => void;
    className?: string;
    isFetchingMedia: boolean;
    isMediaReady: boolean;
    isLoadingOverlay?: boolean;
    errorMessage?: string;
    children?: ReactNode;
};

export const MediaCanvasLayout = ({
    width,
    height,
    containerRef,
    onPointerMove,
    className,
    isFetchingMedia,
    isMediaReady,
    isLoadingOverlay = false,
    errorMessage,
    children,
}: MediaCanvasLayoutProps) => {
    const localRef = useRef<HTMLDivElement | null>(null);
    const resolvedRef = containerRef ?? localRef;
    const isLoadingMedia = useSpinDelay(isFetchingMedia, { delay: 400, minDuration: 200 });

    // A new object would make the zoom refit on every render, discarding the user's pan and zoom
    const size = useMemo(() => ({ width, height }), [width, height]);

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
            {errorMessage !== undefined && !isLoadingMedia && (
                <div role='alert' className={classes.errorOverlay}>
                    {errorMessage}
                </div>
            )}
        </div>
    );
};
