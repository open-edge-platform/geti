// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import { BottomProgressBar } from '@/components/bottom-progress-bar/bottom-progress-bar.component';
import { useTranslation } from '@/i18n';
import { Loading } from '@geti-ui/ui';
import { DATE_TIME_FORMAT, useFormatDate } from 'hooks/use-format-date.hook';
import { useInterval } from 'usehooks-ts';

import { formatElapsed } from '../../utils';
import { JobActionsMenu } from './job-actions-menu.component';
import { JobRowLayout, type JobRowProps } from './job-row-layout.component';

const RunningJobElapsed = ({ job }: Pick<JobRowProps, 'job'>) => {
    const { t } = useTranslation();
    const [now, setNow] = useState(Date.now);
    const { started_at, finished_at } = job;

    useInterval(() => setNow(Date.now()), started_at && !finished_at ? 1_000 : null);

    return t('jobs.meta.elapsed', { time: formatElapsed(job, now) });
};

export const RunningJobRow = ({ job, showStatusBadge, projectName, architectureName, onViewLogs }: JobRowProps) => {
    const { t } = useTranslation();
    const formatDateTime = useFormatDate(DATE_TIME_FORMAT);
    const startedAt = formatDateTime(job.started_at);

    return (
        <BottomProgressBar progress={job.progress} color='var(--energy-blue)' ariaLabel={'Job progress'}>
            <JobRowLayout
                job={job}
                showStatusBadge={showStatusBadge}
                projectName={projectName}
                architectureName={architectureName}
                meta={
                    <>
                        {startedAt && `${t('jobs.meta.started', { time: startedAt })} · `}
                        <RunningJobElapsed job={job} />
                        {job.progress > 0 && ` · ${Math.round(job.progress)}%`}
                    </>
                }
                spinner={job.progress === 0 ? <Loading size={'S'} mode={'inline'} /> : undefined}
                actions={<JobActionsMenu job={job} canCancel={job.status === 'RUNNING'} onViewLogs={onViewLogs} />}
            />
        </BottomProgressBar>
    );
};
