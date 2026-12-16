// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from 'react';

import { ImportDatasetSource } from '@/components/import-dataset-source/import-dataset-source.component';
import { ProviderStagingCard } from '@/components/import-dataset-source/provider-staging-card.component';
import type { FileUploadedResponse } from '@/components/import-upload-file/import-upload-file.component';
import { useTranslation } from '@/i18n';
import { Button, ButtonGroup, Content, Dialog, DialogContainer, Divider, Heading, View } from '@geti-ui/ui';
import { OverlayTriggerState } from 'react-stately';

import { useImportDatasetAsNewProject } from '../../../../hooks/storage/use-import-dataset-as-new-project.hook';
import { LARGE_DIALOG_SIZE } from '../../../../shared/dialog-sizes';
import { isNonEmptyString } from '../../../../shared/util';
import { useImportDatasetDialog } from '../../providers/import-dataset-dialog-provider.component';
import { ImportDatasetButtons } from './import-dataset-buttons/import-dataset-buttons.component';
import { ImportErrorBoundary } from './import-error-boundary.component';
import { ImportLabelMapping } from './import-label-mapping/import-label-mapping.component';
import { ImportLoadingCard } from './import-loading-card.component';
import { ImportProcess } from './import-process/import-process.component';
import { ImportTaskSelection } from './import-task-selection/import-task-selection.component';
import { ProgressStepper } from './progress-stepper/progress-stepper.component';

import classes from './import-dataset-as-new-project.module.scss';

type ImportDatasetAsNewProjectProps = {
    dialogState: OverlayTriggerState;
};

export const ImportDatasetAsNewProject = ({ dialogState }: ImportDatasetAsNewProjectProps) => {
    const { t } = useTranslation();
    const { appendImportEntry, getImportEntry, deleteImportEntry, updateImportEntry } = useImportDatasetAsNewProject();
    const { currentStagedId, setCurrentStagedId, currentStep: dialogStep, setCurrentStep } = useImportDatasetDialog();

    const entry = currentStagedId ? getImportEntry(currentStagedId) : null;
    const currentStep = dialogStep === 'staging' ? (entry?.step ?? 'uploading') : dialogStep;
    const staging = entry?.staging;

    const handleFileUploaded = (response: FileUploadedResponse) => {
        appendImportEntry({ ...response, step: 'preparing', importJobId: null });
        setCurrentStep('preparing');
        setCurrentStagedId(response.stagedDatasetId);
    };

    const handleFilePrepared = () => {
        setCurrentStep('taskTypeSelection');
    };

    return (
        <DialogContainer onDismiss={dialogState.close}>
            {dialogState.isOpen && (
                <Dialog aria-label={'import-dataset-dialog'} {...LARGE_DIALOG_SIZE}>
                    <Heading>{t('project.import.title')}</Heading>
                    <Divider />
                    <Content UNSAFE_className={classes.container}>
                        <ProgressStepper currentStep={currentStep} />

                        <ImportErrorBoundary>
                            <Suspense fallback={<ImportLoadingCard />}>
                                <View flex={'1'} width={'100%'} backgroundColor={'gray-50'}>
                                    {currentStep === 'uploading' && (
                                        <ImportDatasetSource
                                            formatOptions={'Geti, COCO, YOLO, VOC'}
                                            initialSource={staging?.source}
                                            onClose={dialogState.close}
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
                                                dialogState.close();
                                            }}
                                            onPreparationFailed={(preparationFailed) =>
                                                updateImportEntry(entry.stagedDatasetId, {
                                                    staging: { ...staging, preparationFailed },
                                                })
                                            }
                                        />
                                    )}

                                    {currentStep === 'preparing' && isNonEmptyString(currentStagedId) && (
                                        <ImportProcess
                                            stagedDatasetId={currentStagedId}
                                            onFilePrepared={handleFilePrepared}
                                        />
                                    )}

                                    {currentStep === 'taskTypeSelection' && isNonEmptyString(currentStagedId) && (
                                        <ImportTaskSelection stagedDatasetId={currentStagedId} />
                                    )}

                                    {currentStep === 'labelMapping' && isNonEmptyString(currentStagedId) && (
                                        <ImportLabelMapping stagedDatasetId={currentStagedId} />
                                    )}
                                </View>
                            </Suspense>
                        </ImportErrorBoundary>
                    </Content>

                    {currentStep === 'staging' && (
                        <ButtonGroup>
                            <Button variant='secondary' onPress={dialogState.close}>
                                {t('common.actions.hide')}
                            </Button>
                        </ButtonGroup>
                    )}
                    {currentStep !== 'uploading' && currentStep !== 'staging' && (
                        <ImportDatasetButtons
                            currentStep={currentStep}
                            stagedDatasetId={currentStagedId}
                            onClose={dialogState.close}
                        />
                    )}
                </Dialog>
            )}
        </DialogContainer>
    );
};
