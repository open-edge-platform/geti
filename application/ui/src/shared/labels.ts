// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { createContext, useContext } from 'react';

import type { Label, TaskType } from '@/api/types';
import { useTranslation, type TranslateFn } from '@/i18n';
import { useProject } from 'hooks/api/project.hook';
import { negate } from 'lodash-es';

import { isClassificationTask } from './task-type-guards';
import type { AnnotationLabel, AnnotationLabelRef } from './types';

export const EMPTY_LABEL_ID = 'empty-label';

export const isEmptyLabel = <T extends { id: string }>({ id }: T): boolean => id === EMPTY_LABEL_ID;
export const isNonEmptyLabel = negate(isEmptyLabel);

const getEmptyLabel = (taskType: TaskType, exclusiveLabels: boolean, t: TranslateFn): Label | null => {
    if (isClassificationTask(taskType)) {
        const isMultiLabel = exclusiveLabels === false;

        if (isMultiLabel) {
            return { id: EMPTY_LABEL_ID, name: t('labels.empty.noLabel'), color: 'var(--no-label)', hotkey: 'N' };
        }

        return null;
    }

    return { id: EMPTY_LABEL_ID, name: t('labels.empty.noObject'), color: 'var(--no-label)', hotkey: 'N' };
};

export const useProjectLabelsWithEmptyLabel = (): Label[] => {
    const { t } = useTranslation();
    const { data: project } = useProject();
    const { labels = [], exclusive_labels, task_type } = project.task;

    const label = getEmptyLabel(task_type, exclusive_labels, t);

    return label ? [...labels, label] : labels;
};

export const filterOutEmptyLabels = <T extends Pick<Label, 'id'>>(labels: T[]): T[] =>
    labels.filter((label) => label.id !== EMPTY_LABEL_ID);

export const AnnotationLabelsContext = createContext<Label[] | undefined>(undefined);

export const useLabelResolver = () => {
    const projectLabels = useProjectLabelsWithEmptyLabel();
    const annotationLabels = useContext(AnnotationLabelsContext);
    const labels = annotationLabels?.length ? annotationLabels : projectLabels;

    const labelMap = new Map(labels.map((label) => [label.id, label]));

    const getLabel = (id: string): Label | undefined =>
        labelMap.get(id) ?? (id === EMPTY_LABEL_ID ? projectLabels.find(isEmptyLabel) : undefined);

    const resolveAnnotationLabel = (ref: AnnotationLabelRef): AnnotationLabel | undefined => {
        const label = getLabel(ref.id);

        if (label === undefined) {
            return undefined;
        }

        return ref.probability !== undefined ? { ...label, probability: ref.probability } : label;
    };

    return { getLabel, resolveAnnotationLabel };
};
