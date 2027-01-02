// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useRef, useState, type ComponentRef, type FormEvent } from 'react';

import { fetchClient } from '@/api';
import type { RoboflowUniverseSource } from '@/api/types';
import { useTranslation } from '@/i18n';
import { Button, ButtonGroup, Flex, Form, Radio, RadioGroup, TextField, View } from '@geti-ui/ui';
import { useMutation } from '@tanstack/react-query';
import type { DatasetImportState } from 'hooks/storage/utils';

import { ImportUploadFile, type FileUploadedResponse } from '../import-upload-file/import-upload-file.component';
import { getRoboflowDatasetName } from './roboflow-dataset-link.component';

type ImportDatasetSourceProps = {
    formatOptions: string;
    initialSource?: RoboflowUniverseSource;
    onFileUploaded: (response: FileUploadedResponse) => void;
    onStaged: (entry: DatasetImportState<'staging'>, showProgress: boolean) => void;
    onClose: () => void;
};

const SLUG_PATTERN = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/;
const isVersion = (value: string) => /^[0-9]+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) > 0;

export const ImportDatasetSource = ({
    formatOptions,
    initialSource,
    onFileUploaded,
    onStaged,
    onClose,
}: ImportDatasetSourceProps) => {
    const { t } = useTranslation();
    const [sourceType, setSourceType] = useState(initialSource ? 'roboflow' : 'upload');
    const [workspace, setWorkspace] = useState(initialSource?.workspace ?? '');
    const [project, setProject] = useState(initialSource?.project ?? '');
    const [version, setVersion] = useState(initialSource ? String(initialSource.version) : '');
    const [privateKey, setPrivateKey] = useState('');
    const [showKey, setShowKey] = useState(false);
    const keyRef = useRef<ComponentRef<typeof TextField>>(null);
    const apiKey = useRef('');
    const submitting = useRef(false);

    useEffect(() => {
        if (initialSource) {
            keyRef.current?.focus();
        }
    }, [initialSource]);

    const stage = useMutation({
        mutationFn: async (source: RoboflowUniverseSource) => {
            // Keep the key out of mutation variables, which React Query retains in its cache.
            const key = apiKey.current;
            apiKey.current = '';
            const { data } = await fetchClient.POST('/api/staged_datasets:from-provider', {
                body: { source, credentials: { api_key: key } },
            });

            if (data?.job_type !== 'stage_dataset_from_provider' || !('source' in data.metadata)) {
                throw new Error('Provider staging request failed');
            }

            return {
                stagedDatasetId: data.metadata.staged_dataset_id,
                fileName: getRoboflowDatasetName(source),
                staging: { jobId: data.job_id, source },
                size: 0,
                prepareJobId: null,
                importJobId: null,
                step: 'staging' as const,
            };
        },
        networkMode: 'always',
        retry: false,
        meta: { error: { notify: () => false } },
        onSuccess: (entry) => onStaged(entry, keyRef.current !== null),
        onError: () => keyRef.current?.focus(),
        onSettled: () => {
            submitting.current = false;
            apiKey.current = '';
        },
    });

    const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
        event.preventDefault();
        const key = privateKey.trim();
        if (
            submitting.current ||
            !SLUG_PATTERN.test(workspace) ||
            !SLUG_PATTERN.test(project) ||
            !isVersion(version) ||
            !key
        ) {
            return;
        }

        submitting.current = true;
        apiKey.current = key;
        setPrivateKey('');
        setShowKey(false);
        stage.mutate({ provider: 'roboflow_universe', workspace, project, version: Number(version) });
    };

    const validateSlug = (value: string) => (SLUG_PATTERN.test(value) ? null : t('roboflowImport.slugError'));

    return (
        <Flex
            direction='column'
            gap='size-200'
            height='100%'
            UNSAFE_style={{ padding: 'var(--spectrum-global-dimension-size-275)' }}
        >
            <RadioGroup
                label={t('inference.sources.title')}
                orientation='horizontal'
                value={sourceType}
                onChange={(value) => {
                    setPrivateKey('');
                    setShowKey(false);
                    stage.reset();
                    setSourceType(value);
                }}
                isDisabled={stage.isPending}
            >
                <Radio value='upload'>{t('roboflowImport.uploadFile')}</Radio>
                <Radio value='roboflow'>{t('roboflowImport.provider')}</Radio>
            </RadioGroup>
            {sourceType === 'upload' ? (
                <>
                    <View flex='1'>
                        <ImportUploadFile formatOptions={formatOptions} onFileUploaded={onFileUploaded} />
                    </View>
                    <ButtonGroup align='end'>
                        <Button onPress={onClose} variant='secondary'>
                            {t('common.actions.cancel')}
                        </Button>
                    </ButtonGroup>
                </>
            ) : (
                <Form onSubmit={handleSubmit} validationBehavior='native'>
                    <TextField
                        isRequired
                        isReadOnly={stage.isPending}
                        label={t('roboflowImport.workspace')}
                        value={workspace}
                        onChange={setWorkspace}
                        validate={validateSlug}
                    />
                    <TextField
                        isRequired
                        isReadOnly={stage.isPending}
                        label={t('roboflowImport.project')}
                        value={project}
                        onChange={setProject}
                        validate={validateSlug}
                    />
                    <TextField
                        isRequired
                        isReadOnly={stage.isPending}
                        label={t('roboflowImport.version')}
                        inputMode='numeric'
                        value={version}
                        onChange={setVersion}
                        validate={(value) => (isVersion(value) ? null : t('roboflowImport.versionError'))}
                    />
                    <Flex gap='size-100' alignItems='start'>
                        <TextField
                            ref={keyRef}
                            isRequired
                            isReadOnly={stage.isPending}
                            label={t('roboflowImport.privateKey')}
                            type={showKey ? 'text' : 'password'}
                            value={privateKey}
                            autoComplete='off'
                            spellCheck='false'
                            description={t('roboflowImport.keyDescription')}
                            validationState={stage.isError ? 'invalid' : undefined}
                            errorMessage={stage.isError ? t('roboflowImport.sourceError') : undefined}
                            onChange={(value) => {
                                setPrivateKey(value);
                                if (stage.isError) {
                                    stage.reset();
                                }
                            }}
                            validate={(value) => (value.trim() ? null : t('roboflowImport.keyError'))}
                        />
                        <Button
                            marginTop='size-250'
                            variant='secondary'
                            isDisabled={stage.isPending}
                            onPress={() => setShowKey(!showKey)}
                        >
                            {showKey ? t('roboflowImport.hideKey') : t('roboflowImport.showKey')}
                        </Button>
                    </Flex>
                    <ButtonGroup align='end'>
                        <Button onPress={onClose} variant='secondary'>
                            {t(stage.isPending ? 'common.actions.hide' : 'common.actions.cancel')}
                        </Button>
                        <Button type='submit' variant='accent' isPending={stage.isPending} isDisabled={stage.isPending}>
                            {t('roboflowImport.download')}
                        </Button>
                    </ButtonGroup>
                </Form>
            )}
        </Flex>
    );
};
