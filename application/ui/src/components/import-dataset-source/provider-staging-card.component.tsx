// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useEffectEvent, useState } from 'react';

import { $api, fetchClient } from '@/api';
import { useTranslation } from '@/i18n';
import { Button, ProgressBar } from '@geti-ui/ui';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { ACTIVE_JOB_STATUSES, useStreamJobDetail } from 'hooks/api/jobs/jobs.hook';
import { isInvalidJob } from 'hooks/api/util';
import type { ProviderStaging } from 'hooks/storage/utils';

import { getQueryKey } from '../../query-client/query-client';
import { formatBytes } from '../../shared/util';
import { JobStatusCard } from '../job-status-card/job-status-card.component';

type ProviderStagingCardProps = {
    staging: ProviderStaging;
    stagedDatasetId: string;
    title: string;
    onOpen?: () => void;
    onDismiss: () => void;
    onEdit: () => void;
    onPreparationFailed: (failed: boolean) => void;
    onPrepared?: (preparation: { size: number; prepareJobId: string }) => void;
};

// The list owns the handoff. Keep it single-flight if the list remounts while the request is pending.
const preparing = new Set<string>();

export const ProviderStagingCard = ({
    staging,
    stagedDatasetId,
    title,
    onOpen,
    onDismiss,
    onEdit,
    onPreparationFailed,
    onPrepared,
}: ProviderStagingCardProps) => {
    const { t } = useTranslation();
    const queryClient = useQueryClient();
    const [pollingJobId, setPollingJobId] = useState<string>();
    const jobParams = { params: { path: { job_id: staging.jobId } } };
    const jobKey = getQueryKey(['get', '/api/jobs/{job_id}', jobParams]);
    const {
        data: job,
        error,
        isError,
        refetch,
    } = $api.useQuery('get', '/api/jobs/{job_id}', jobParams, {
        refetchInterval: ({ state }) => {
            const isActive = !state.data || ACTIVE_JOB_STATUSES.includes(state.data.status);
            return pollingJobId === staging.jobId && isActive && !isInvalidJob(state.error) ? 2000 : false;
        },
        refetchIntervalInBackground: true,
    });
    useStreamJobDetail(onPrepared ? staging.jobId : null, () => setPollingJobId(staging.jobId));

    const cancel = $api.useMutation('post', '/api/jobs/{job_id}:cancel', {
        onSuccess: (updatedJob) => {
            queryClient.setQueryData<typeof updatedJob>(jobKey, (previous) =>
                previous && !ACTIVE_JOB_STATUSES.includes(previous.status) ? previous : updatedJob
            );
        },
        onError: () => void refetch(),
    });
    const prepare = useMutation({
        mutationFn: async () => {
            const { data: dataset } = await fetchClient.GET('/api/staged_datasets/{staged_dataset_id}', {
                params: { path: { staged_dataset_id: stagedDatasetId } },
            });
            if (!dataset) {
                throw new Error('Staged dataset unavailable');
            }

            const { data: prepareJob } = await fetchClient.POST('/api/jobs', {
                body: { job_type: 'prepare_dataset_for_import', staged_dataset_id: stagedDatasetId },
            });
            if (!prepareJob || prepareJob.status === 'CANCELLING' || prepareJob.status === 'CANCELLED') {
                throw new Error('Dataset preparation request failed');
            }

            return { size: dataset.size, prepareJobId: prepareJob.job_id };
        },
        meta: { error: { notify: () => false }, invalidateQueries: [['get', '/api/jobs']] },
        onSuccess: onPrepared,
        onError: () => onPreparationFailed(true),
        onSettled: () => preparing.delete(stagedDatasetId),
    });

    const startPreparation = useEffectEvent(() => {
        if (preparing.has(stagedDatasetId)) {
            return;
        }
        preparing.add(stagedDatasetId);
        prepare.mutate();
    });
    const shouldPrepare = onPrepared !== undefined && job?.status === 'DONE' && !staging.preparationFailed;
    useEffect(() => {
        if (shouldPrepare) {
            startPreparation();
        }
    }, [shouldPrepare]);

    const isCancelling = cancel.isPending || job?.status === 'CANCELLING';
    const isCancelled = job?.status === 'CANCELLED';
    const isFailed = job?.status === 'FAILED';
    const hasStatusError = isError;
    const isActive = !job || ACTIVE_JOB_STATUSES.includes(job.status);
    const status = isCancelling
        ? `${t('jobs.status.cancelling')}…`
        : isCancelled
          ? t('common.status.cancelled')
          : isFailed
            ? t('roboflowImport.downloadFailed')
            : hasStatusError
              ? t('roboflowImport.statusError')
              : staging.preparationFailed
                ? t('roboflowImport.prepareStartError')
                : job?.status === 'DONE'
                  ? t('roboflowImport.preparing')
                  : t('roboflowImport.downloading');
    const hasError = isFailed || hasStatusError || staging.preparationFailed;
    const metadata = job?.metadata;
    const received = metadata && 'bytes_received' in metadata ? metadata.bytes_received : null;
    const total = metadata && 'bytes_total' in metadata ? metadata.bytes_total : null;
    const hasDownloadProgress = job?.status === 'RUNNING' && received != null && total != null && total > 0;

    return (
        <JobStatusCard
            title={title}
            bottomIconMessage={
                <>
                    <div role={hasError ? 'alert' : 'status'}>{status}</div>
                    {hasDownloadProgress && (
                        <div>
                            {t('common.labels.bytesTransferred', {
                                transferred: formatBytes(received),
                                total: formatBytes(total),
                            })}
                        </div>
                    )}
                    {!hasError && !isCancelled && (
                        <ProgressBar
                            aria-label={status}
                            size='S'
                            isIndeterminate={!hasDownloadProgress}
                            value={hasDownloadProgress ? (received / total) * 100 : undefined}
                        />
                    )}
                </>
            }
            bottomLeftMessage={
                isFailed
                    ? job.message === 'Could not access the requested Roboflow dataset version'
                        ? t('roboflowImport.sourceError')
                        : (job.message ?? t('roboflowImport.sourceError'))
                    : undefined
            }
            actionButtons={
                <>
                    {onOpen && (
                        <Button variant='secondary' onPress={onOpen}>
                            {t('roboflowImport.viewStatus')}
                        </Button>
                    )}
                    {isActive && !hasStatusError && (
                        <Button
                            variant='negative'
                            isDisabled={isCancelling || !job}
                            onPress={() => cancel.mutate(jobParams)}
                        >
                            {isCancelling ? `${t('jobs.status.cancelling')}…` : t('common.actions.cancel')}
                        </Button>
                    )}
                    {(isFailed || isCancelled) && (
                        <Button variant='secondary' onPress={onEdit}>
                            {t('roboflowImport.editSource')}
                        </Button>
                    )}
                    {hasStatusError && (
                        <Button variant='secondary' onPress={() => void refetch()}>
                            {t('common.actions.refresh')}
                        </Button>
                    )}
                    {staging.preparationFailed && (
                        <Button variant='secondary' onPress={() => onPreparationFailed(false)}>
                            {t('roboflowImport.retryPreparation')}
                        </Button>
                    )}
                    {(isFailed || isCancelled || isInvalidJob(error)) && (
                        <Button variant='secondary' onPress={onDismiss}>
                            {t('common.actions.dismiss')}
                        </Button>
                    )}
                </>
            }
        />
    );
};
