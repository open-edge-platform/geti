// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import { useTranslation } from '@/i18n';
import { Content, ContextualHelp, Divider, Flex, Heading, NumberField, Slider, Switch, Text } from '@geti-ui/ui';
import { usePatchPipeline, usePipeline } from 'hooks/api/pipeline.hook';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

const DEFAULTS = {
    RATE: 12,
    CONFIDENCE_THRESHOLD: 0.5,
    MIN_SAMPLING_INTERVAL: 2.5,
} as const;

const MIN_FRAME_SAMPLING_VALUE = 0.1;

const isPositiveFiniteNumber = (value: number): boolean => Number.isFinite(value) && value > 0;

export const DataCollection = () => {
    const { t } = useTranslation();
    const projectId = useProjectIdentifier();
    const pipelineQuery = usePipeline();
    const patchPipelineMutation = usePatchPipeline();

    const policies = pipelineQuery.data?.data_collection?.policies ?? [];
    const ratePolicy = policies.find((policy) => policy.type === 'fixed_rate');
    const confidencePolicy = policies.find((policy) => policy.type === 'confidence_threshold');

    // `null` means that the dataset size is not limited: the field is then empty.
    const maxDatasetSize = pipelineQuery.data?.data_collection?.max_dataset_size ?? null;
    const savePredictions = pipelineQuery.data?.data_collection?.save_predictions ?? false;
    const serverRate = ratePolicy?.rate ?? DEFAULTS.RATE;
    const serverConfidenceThreshold = confidencePolicy?.confidence_threshold ?? DEFAULTS.CONFIDENCE_THRESHOLD;

    const [localRateFrames, setLocalRateFrames] = useState<number | null>(null);
    const [localRateSeconds, setLocalRateSeconds] = useState(1);
    const [localConfidenceThreshold, setLocalConfidenceThreshold] = useState<number | null>(null);

    const rateFrames = localRateFrames ?? serverRate * localRateSeconds;
    const isUpdating = patchPipelineMutation.isPending;

    const updateRatePolicy = (frames: number, seconds: number) => {
        setLocalRateFrames(frames);
        setLocalRateSeconds(seconds);

        if (!isPositiveFiniteNumber(frames) || !isPositiveFiniteNumber(seconds)) {
            return;
        }

        updatePolicies({ rate: frames / seconds });
    };

    const updatePolicies = (updates: {
        maxDatasetSize?: number | null;
        savePredictions?: boolean;
        rateEnabled?: boolean;
        rate?: number;
        confidenceEnabled?: boolean;
        confidenceThreshold?: number;
    }) => {
        const newDataCollectionPolicies = {
            // Only an edit of the size field changes the limit, and clearing the field removes it.
            max_dataset_size: updates.maxDatasetSize === undefined ? maxDatasetSize : updates.maxDatasetSize,
            save_predictions: updates.savePredictions ?? savePredictions,
            policies: [
                {
                    type: 'fixed_rate' as const,
                    rate: updates.rate ?? serverRate,
                    enabled: updates.rateEnabled ?? ratePolicy?.enabled ?? false,
                },
                {
                    type: 'confidence_threshold' as const,
                    confidence_threshold: updates.confidenceThreshold ?? serverConfidenceThreshold,
                    min_sampling_interval: confidencePolicy?.min_sampling_interval ?? DEFAULTS.MIN_SAMPLING_INTERVAL,
                    enabled: updates.confidenceEnabled ?? confidencePolicy?.enabled ?? false,
                },
            ],
        };

        patchPipelineMutation.mutate(
            {
                params: { path: { project_id: projectId } },
                body: { data_collection: newDataCollectionPolicies },
            },
            {
                onError: () => {
                    setLocalRateFrames(null);
                    setLocalRateSeconds(1);
                },
                onSettled: () => {
                    if (updates.rate !== undefined) {
                        setLocalRateFrames(null);
                    }

                    setLocalConfidenceThreshold(null);
                },
            }
        );
    };

    return (
        <Flex direction={'column'} minHeight={0} height={'100%'}>
            <Flex direction={'column'} flex={1} UNSAFE_style={{ overflow: 'hidden auto' }}>
                <Heading level={3} margin={0}>
                    {t('inference.collection.maxDatasetSize.title')}
                </Heading>

                <Text marginY={'size-100'}>{t('inference.collection.maxDatasetSize.description')}</Text>

                <NumberField
                    label={t('common.labels.size')}
                    width={'100%'}
                    minValue={1}
                    step={1}
                    value={maxDatasetSize ?? Number.NaN}
                    onChange={(nextMaxDatasetSize) => {
                        updatePolicies({
                            maxDatasetSize: Number.isNaN(nextMaxDatasetSize) ? null : nextMaxDatasetSize,
                        });
                    }}
                    isDisabled={isUpdating}
                />

                <Divider marginY={'size-400'} size={'S'} />

                <Flex alignItems={'center'}>
                    <Switch
                        isEmphasized
                        isSelected={savePredictions}
                        onChange={(enabled) => updatePolicies({ savePredictions: enabled })}
                        isDisabled={isUpdating}
                    >
                        {t('inference.collection.savePredictions')}
                    </Switch>

                    <ContextualHelp variant={'info'}>
                        <Heading>{t('inference.collection.savePredictionsHelp.title')}</Heading>
                        <Content>
                            <Flex direction={'column'} gap={'size-100'}>
                                <Text>{t('inference.collection.savePredictionsHelp.description')}</Text>
                                <Text>{t('inference.collection.savePredictionsHelp.warning')}</Text>
                                <Text>{t('inference.collection.savePredictionsHelp.editing')}</Text>
                            </Flex>
                        </Content>
                    </ContextualHelp>
                </Flex>

                <Divider marginY={'size-400'} size={'S'} />

                <Heading level={3} margin={0}>
                    {t('inference.collection.captureRate.title')}
                </Heading>

                <Text marginY={'size-100'}>{t('inference.collection.captureRate.description')}</Text>

                <Switch
                    isEmphasized
                    isSelected={ratePolicy?.enabled ?? false}
                    onChange={(enabled) => updatePolicies({ rateEnabled: enabled })}
                    marginBottom={'size-200'}
                    isDisabled={isUpdating}
                >
                    {t('inference.collection.captureRate.toggleLabel')}
                </Switch>

                <Flex direction='row' gap='size-100' alignItems={'end'} marginBottom={'size-200'}>
                    <NumberField
                        label={t('common.labels.frames')}
                        minValue={MIN_FRAME_SAMPLING_VALUE}
                        step={0.1}
                        value={rateFrames}
                        onChange={(nextFrames) => updateRatePolicy(nextFrames, localRateSeconds)}
                        isDisabled={!ratePolicy?.enabled || isUpdating}
                    />
                    <Text>{t('common.labels.every')}</Text>
                    <NumberField
                        label={t('common.labels.seconds')}
                        minValue={1}
                        step={1}
                        value={localRateSeconds}
                        onChange={(nextSeconds) => updateRatePolicy(rateFrames, nextSeconds)}
                        isDisabled={!ratePolicy?.enabled || isUpdating}
                    />
                </Flex>

                <Divider marginY={'size-400'} size={'S'} />

                <Heading level={3} margin={0}>
                    {t('inference.confidenceThreshold.label')}
                </Heading>

                <Text marginY={'size-100'}>{t('inference.collection.confidenceThreshold.description')}</Text>

                <Switch
                    isEmphasized
                    isSelected={confidencePolicy?.enabled ?? false}
                    onChange={(enabled) => updatePolicies({ confidenceEnabled: enabled })}
                    isDisabled={isUpdating}
                >
                    {t('inference.confidenceThreshold.label')}
                </Switch>

                <Slider
                    isFilled
                    step={0.01}
                    minValue={0}
                    maxValue={1}
                    value={localConfidenceThreshold ?? serverConfidenceThreshold}
                    onChange={setLocalConfidenceThreshold}
                    onChangeEnd={(confidenceThreshold) => updatePolicies({ confidenceThreshold })}
                    marginY={'size-200'}
                    label={t('inference.collection.confidenceThreshold.sliderLabel')}
                    isDisabled={!confidencePolicy?.enabled || isUpdating}
                />
            </Flex>
        </Flex>
    );
};
