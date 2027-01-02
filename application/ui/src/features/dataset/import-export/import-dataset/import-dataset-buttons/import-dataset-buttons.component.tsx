// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { ImportJobProcessButtons } from '@/components/import-job-process/import-job-process-buttons.component';
import { useTranslation } from '@/i18n';
import { Button, ButtonGroup } from '@geti-ui/ui';

import { useImportDatasetToProject } from '../../../../../hooks/storage/use-import-dataset-to-project.hook';
import { ImportDatasetToProjectState } from '../../../../../shared/import-dataset-state';
import { LabelMappingButtons } from '../label-mapping/label-mapping-buttons.component';

type ImportDatasetButtonsProps = {
    onClose: () => void;
    stagedDatasetId: string | null;
    currentStep: ImportDatasetToProjectState;
    isImportDisabled?: boolean;
};

export const ImportDatasetButtons = ({
    currentStep,
    stagedDatasetId,
    onClose,
    isImportDisabled,
}: ImportDatasetButtonsProps) => {
    const { t } = useTranslation();
    const { getImportEntry, deleteImportEntry } = useImportDatasetToProject();
    const { prepareJobId } = getImportEntry(stagedDatasetId ?? '') ?? { prepareJobId: null };

    if (stagedDatasetId === null || prepareJobId === null) {
        return (
            <ButtonGroup>
                <Button onPress={onClose} variant='secondary'>
                    {t('common.actions.cancel')}
                </Button>
            </ButtonGroup>
        );
    }

    if (currentStep === 'preparing') {
        return (
            <ImportJobProcessButtons
                onClose={onClose}
                prepareJobId={prepareJobId}
                stagedDatasetId={stagedDatasetId}
                deleteEntry={() => deleteImportEntry(stagedDatasetId)}
            />
        );
    }

    if (currentStep === 'labelMapping') {
        return (
            <LabelMappingButtons
                stagedDatasetId={stagedDatasetId}
                onClose={onClose}
                isImportDisabled={isImportDisabled}
            />
        );
    }

    return (
        <ButtonGroup>
            <Button onPress={onClose} variant='secondary'>
                {t('common.actions.cancel')}
            </Button>
        </ButtonGroup>
    );
};
