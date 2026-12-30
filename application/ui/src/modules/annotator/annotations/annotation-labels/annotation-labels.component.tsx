// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { PointerEvent, useMemo } from 'react';

import { useTranslation } from '@/i18n';
import { useNumberFormatter } from '@geti-ui/ui';

import { useLabelResolver } from '../../../../shared/labels';
import type { AnnotationLabel, AnnotationLabelRef } from '../../../../shared/types';
import { isPrediction } from '../utils';

import classes from './annotation-labels.module.scss';

// Screen-space dimensions for the foreignObject hit area
const LABEL_HEIGHT_PX = 24;
const LABEL_MAX_WIDTH_PX = 1000;

// Offset accounts for stroke width (half of the 3px) and small adjustment to prevent antialiasing issues
const RECT_OFFSET_X_PX = -1.5;
const RECT_OFFSET_Y_PX = -1.3;

type AnnotationLabelsProps = {
    labels: AnnotationLabelRef[];
    onRemove: (labelId: string) => void;
    useBottomCorners?: boolean;
    isRemovable?: boolean;
};

export const AnnotationLabels = ({
    labels,
    onRemove,
    useBottomCorners = false,
    isRemovable = true,
}: AnnotationLabelsProps) => {
    const { resolveAnnotationLabel } = useLabelResolver();
    const { t } = useTranslation();
    const percentFormatter = useNumberFormatter({ style: 'percent' });

    const getLabelText = (label: AnnotationLabel) => {
        return `${label.name} ${isPrediction(label) ? percentFormatter.format(label.probability) : ''}`.trim();
    };

    const placeholderLabel = useMemo(
        () => ({
            id: crypto.randomUUID(),
            name: 'No label',
            color: 'var(--annotation-fill)',
            isPrediction: false,
        }),
        []
    );

    const onDeleteLabel = (labelId: string) => (event: PointerEvent) => {
        event.preventDefault();
        event.stopPropagation();
        onRemove(labelId);
    };

    const resolvedLabels = labels.map(resolveAnnotationLabel).filter((label) => label !== undefined);
    const displayLabels = resolvedLabels.length ? resolvedLabels : [placeholderLabel];

    return (
        <g className={classes.labelsScale}>
            <foreignObject
                x={useBottomCorners ? -LABEL_MAX_WIDTH_PX / 2 : RECT_OFFSET_X_PX}
                y={useBottomCorners ? -LABEL_HEIGHT_PX / 2 : -LABEL_HEIGHT_PX + RECT_OFFSET_Y_PX}
                width={LABEL_MAX_WIDTH_PX}
                height={LABEL_HEIGHT_PX}
                overflow='visible'
                pointerEvents='none'
                aria-label={`Annotation labels`}
            >
                <div className={useBottomCorners ? classes.labelsWrapperPolygon : classes.labelsWrapperRect}>
                    <div className={classes.labelsContainer}>
                        {displayLabels.map((label, index) => {
                            const isFirst = index === 0;
                            const isLast = index === displayLabels.length - 1;
                            const isPlaceholder = !resolvedLabels.length;

                            return (
                                <div
                                    key={label.id}
                                    className={classes.label}
                                    style={{
                                        '--label-color': label.color,
                                        '--border-top-left': isFirst ? 'var(--spectrum-global-dimension-size-50)' : '0',
                                        '--border-top-right': isLast ? 'var(--spectrum-global-dimension-size-50)' : '0',
                                        '--border-bottom-left':
                                            useBottomCorners && isFirst
                                                ? 'var(--spectrum-global-dimension-size-50)'
                                                : '0',
                                        '--border-bottom-right':
                                            useBottomCorners && isLast
                                                ? 'var(--spectrum-global-dimension-size-50)'
                                                : '0',
                                    }}
                                    aria-label={`label ${label.name} background`}
                                >
                                    <span aria-label={`label ${label.name}`}>
                                        {isPlaceholder ? t('labels.empty.noLabel') : getLabelText(label)}
                                    </span>
                                    {!isPlaceholder && isRemovable && (
                                        <button
                                            className={classes.removeButton}
                                            onPointerDown={onDeleteLabel(label.id)}
                                            aria-label={`Remove ${label.name}`}
                                        >
                                            ×
                                        </button>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                </div>
            </foreignObject>
        </g>
    );
};
