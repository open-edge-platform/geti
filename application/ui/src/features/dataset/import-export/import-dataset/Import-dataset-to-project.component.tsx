// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { ImportDatasetSource } from '@/components/import-dataset-source/import-dataset-source.component';
import { ProviderStagingCard } from '@/components/import-dataset-source/provider-staging-card.component';
import type { FileUploadedResponse } from '@/components/import-upload-file/import-upload-file.component';
import { getFormatOptions } from '@/components/util';
import { useTranslation } from '@/i18n';
import { Button, ButtonGroup, Content, Dialog, DialogContainer, Divider, Heading } from '@geti-ui/ui';
import { useProject } from 'hooks/api/project.hook';
import { useStagedDataset } from 'hooks/api/staged-dataset.hook';
import { useImportDatasetToProject } from 'hooks/storage/use-import-dataset-to-project.hook';

import { LARGE_DIALOG_SIZE } from '../../../../shared/dialog-sizes';
import { isNonEmptyString } from '../../../../shared/util';
import { useImportDatasetDialogState } from '../../providers/export-import-dataset-dialog-provider.component';
import { ImportDatasetButtons } from './import-dataset-buttons/import-dataset-buttons.component';
import { ImportProcess } from './import-process/import-process.component';
import { LabelMapping } from './label-mapping/label-mapping.component';

export const ImportDatasetToProject = () => {
    const { t } = useTranslation();
    const { data: selectedProject } = useProject();

    const { appendImportEntry, getImportEntry, deleteImportEntry, updateImportEntry } = useImportDatasetToProject();
    const {
        datasetImportDialogState,
        currentStep: dialogStep,
        currentStagedId,
        setCurrentStep,
        setCurrentStagedId,
    } = useImportDatasetDialogState();

    const formatOptions = getFormatOptions(selectedProject.task)
        .map(({ label }) => label)
        .join(', ');

    const entry = currentStagedId ? getImportEntry(currentStagedId) : null;
    const currentStep = dialogStep === 'staging' ? (entry?.step ?? 'uploading') : dialogStep;
    const staging = entry?.staging;
    const isProviderReview = datasetImportDialogState.isOpen && staging !== undefined && currentStep === 'labelMapping';
    const { data: stagedDataset } = useStagedDataset(isProviderReview ? currentStagedId : null);
    const annotationType = stagedDataset?.metadata?.annotation_type;
    const { task_type: taskType, exclusive_labels: exclusiveLabels } = selectedProject.task;
    const isTaskMismatch =
        (annotationType === 'label' && taskType !== 'classification') ||
        ((annotationType === 'bounding_box' || annotationType === 'polygon') &&
            taskType === 'classification' &&
            exclusiveLabels);

    const handleFileUploaded = (response: FileUploadedResponse) => {
        setCurrentStep('preparing');
        setCurrentStagedId(response.stagedDatasetId);
        appendImportEntry({ ...response, step: 'preparing', importJobId: null });
    };

    return (
        <DialogContainer onDismiss={datasetImportDialogState.close}>
            {datasetImportDialogState.isOpen && (
                <Dialog aria-label={'Import dataset to project'} {...LARGE_DIALOG_SIZE}>
                    <Heading>{t('dataset.import.dialogHeading')}</Heading>
                    <Divider />
                    <Content UNSAFE_style={{ background: 'var(--spectrum-global-color-gray-50)' }}>
                        {currentStep === 'uploading' && (
                            <ImportDatasetSource
                                formatOptions={formatOptions}
                                initialSource={staging?.source}
                                onClose={datasetImportDialogState.close}
                                onFileUploaded={handleFileUploaded}
                                onStaged={(newEntry, showProgress) => {
                                    appendImportEntry(newEntry);
                                    if (entry?.step === 'staging') {
                                        deleteImportEntry(entry.stagedDatasetId);
                                    }
                                    if (showProgress) {
                                        setCurrentStagedId(newEntry.stagedDatasetId);
                                        setCurrentStep('staging');
                                    }
                                }}
                            />
                        )}

                        {currentStep === 'staging' && entry && staging && (
                            <ProviderStagingCard
                                staging={staging}
                                stagedDatasetId={entry.stagedDatasetId}
                                title={entry.fileName}
                                onEdit={() => setCurrentStep('uploading')}
                                onDismiss={() => {
                                    deleteImportEntry(entry.stagedDatasetId);
                                    datasetImportDialogState.close();
                                }}
                                onPreparationFailed={(preparationFailed) =>
                                    updateImportEntry(entry.stagedDatasetId, {
                                        staging: { ...staging, preparationFailed },
                                    })
                                }
                            />
                        )}

                        {currentStep === 'preparing' && isNonEmptyString(currentStagedId) && (
                            <ImportProcess currentStagedId={currentStagedId} />
                        )}

                        {currentStep === 'labelMapping' && isNonEmptyString(currentStagedId) && (
                            <LabelMapping
                                stagedDatasetId={currentStagedId}
                                isTaskMismatch={isTaskMismatch}
                                providerSource={staging?.source}
                            />
                        )}
                    </Content>

                    {currentStep === 'staging' && (
                        <ButtonGroup>
                            <Button variant='secondary' onPress={datasetImportDialogState.close}>
                                {t('common.actions.hide')}
                            </Button>
                        </ButtonGroup>
                    )}
                    {currentStep !== 'uploading' && currentStep !== 'staging' && (
                        <ImportDatasetButtons
                            currentStep={currentStep}
                            stagedDatasetId={currentStagedId}
                            onClose={datasetImportDialogState.close}
                            isImportDisabled={isProviderReview && (!stagedDataset?.ready_for_import || isTaskMismatch)}
                        />
                    )}
                </Dialog>
            )}
        </DialogContainer>
    );
};
