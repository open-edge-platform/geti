// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { CSSProperties, PointerEvent, useMemo } from 'react';

import { useTranslation } from '@/i18n';
import { useNumberFormatter } from '@geti-ui/ui';

import { useLabelResolver } from '../../../../shared/labels';
import type { AnnotationLabel, AnnotationLabelRef } from '../../../../shared/types';
import { isPrediction } from '../utils';

import classes from './annotation-labels.module.scss';

const ANNOTATION_LABELS_ATTR = 'data-annotation-labels';

export const isEventInsideAnnotationLabels = (target: EventTarget | null, annotationId: string): boolean => {
    if (!(target instanceof Element)) {
        return false;
    }

    return target.closest(`[${ANNOTATION_LABELS_ATTR}]`)?.getAttribute(ANNOTATION_LABELS_ATTR) === annotationId;
};

type AnnotationLabelsProps = {
    labels: AnnotationLabelRef[];
    onRemove: (labelId: string) => void;
    x?: number;
    y?: number;
    annotationId?: string;
    useBottomCorners?: boolean;
    isRemovable?: boolean;
};

export const AnnotationLabels = ({
    labels,
    onRemove,
    x = 0,
    y = 0,
    annotationId,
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
        <div
            className={classes.labelsAnchor}
            style={
                {
                    '--label-x': `${x}px`,
                    '--label-y': `${y}px`,
                } as CSSProperties
            }
            aria-label={'Annotation labels'}
            {...(annotationId !== undefined ? { [ANNOTATION_LABELS_ATTR]: annotationId } : {})}
        >
            <div className={useBottomCorners ? classes.labelsContainerPolygon : classes.labelsContainerRect}>
                {displayLabels.map((label, index) => {
                    const isFirst = index === 0;
                    const isLast = index === displayLabels.length - 1;
                    const isPlaceholder = !resolvedLabels.length;

                    return (
                        <div
                            key={label.id}
                            className={classes.label}
                            style={
                                {
                                    '--label-color': label.color,
                                    '--border-top-left': isFirst ? 'var(--spectrum-global-dimension-size-50)' : '0',
                                    '--border-top-right': isLast ? 'var(--spectrum-global-dimension-size-50)' : '0',
                                    '--border-bottom-left':
                                        useBottomCorners && isFirst ? 'var(--spectrum-global-dimension-size-50)' : '0',
                                    '--border-bottom-right':
                                        useBottomCorners && isLast ? 'var(--spectrum-global-dimension-size-50)' : '0',
                                } as CSSProperties
                            }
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
    );
};
