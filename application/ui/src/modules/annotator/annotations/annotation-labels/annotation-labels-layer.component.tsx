// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { createContext, ReactNode, useContext, useState } from 'react';

import { createPortal } from 'react-dom';

const AnnotationLabelsLayerContext = createContext<HTMLDivElement | null | undefined>(undefined);

type AnnotationLabelsLayerProps = {
    children: ReactNode;
    isVisible?: boolean;
};

// Provides an HTML overlay container adjacent to the annotations <svg> so label chips
// are portaled as ordinary HTML rather than rendered inside SVG <foreignObject>.
// WebKit/Safari clips and leaves repaint trails on counter-scaled <foreignObject> elements
// when the canvas is zoomed out.
export const AnnotationLabelsLayer = ({ children, isVisible = true }: AnnotationLabelsLayerProps) => {
    const [container, setContainer] = useState<HTMLDivElement | null>(null);

    return (
        <AnnotationLabelsLayerContext.Provider value={container}>
            {children}
            <div
                ref={setContainer}
                style={{
                    position: 'absolute',
                    inset: 0,
                    pointerEvents: 'none',
                    display: isVisible ? undefined : 'none',
                }}
            />
        </AnnotationLabelsLayerContext.Provider>
    );
};

export const AnnotationLabelsPortal = ({ children }: { children: ReactNode }) => {
    const container = useContext(AnnotationLabelsLayerContext);

    if (container === undefined) {
        throw new Error('AnnotationLabelsPortal must be used within AnnotationLabelsLayer');
    }

    return container ? createPortal(children, container) : null;
};
