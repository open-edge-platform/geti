// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Locator } from '@playwright/test';
import { getMockedProviderStagingJob } from 'mocks/mock-job';
import { getMockedProject } from 'mocks/mock-project';
import { delay, HttpResponse } from 'msw';

import { expect, http, test } from '../fixtures';
import { getMockedPrepareJob, STAGED_DATASET_ID, stagedDatasetWithMetadata } from './utils';

const stageJob = getMockedProviderStagingJob();
const apiKey = 'test-private-key';
const sourceLabel = 'vision-lab / road-signs · v3';
const source = { provider: 'roboflow_universe', workspace: 'vision-lab', project: 'road-signs', version: 3 };

const fillSource = async (dialog: Locator) => {
    await dialog.getByLabel('Workspace').fill('vision-lab');
    await dialog.getByLabel('Project', { exact: true }).fill('road-signs');
    await dialog.getByLabel('Version').fill('3');
    await dialog.getByLabel('Private API key').fill(apiKey);
};

test.beforeEach(({ network }) => {
    network.use(
        http.get('/health', () => HttpResponse.json({ status: 'ok' })),
        http.get('/api/system/info', () => HttpResponse.json({ license_accepted: true, platform: 'linux' })),
        http.get('/api/projects', () => HttpResponse.json([])),
        http.get('/api/jobs', () => HttpResponse.json([]))
    );
});

test('downloads once and advances to task review for a new project', async ({ page, network, importDatasetPage }) => {
    const stagingRequests: unknown[] = [];
    const preparationRequests: unknown[] = [];
    let downloadDone = false;
    let preparationDone = false;
    const getJob = (jobId: string) =>
        jobId === stageJob.job_id
            ? { ...stageJob, status: downloadDone ? ('DONE' as const) : stageJob.status }
            : getMockedPrepareJob({ status: preparationDone ? 'DONE' : 'RUNNING' });

    network.use(
        http.post('/api/staged_datasets:from-provider', async ({ request }) => {
            stagingRequests.push(await request.json());
            await delay(500);
            return HttpResponse.json(stageJob, { status: 202 });
        }),
        http.get('/api/jobs/{job_id}', ({ params }) => HttpResponse.json(getJob(String(params.job_id)))),
        http.get('/api/jobs/{job_id}/status', ({ params }) => {
            return new HttpResponse(`data: ${JSON.stringify(getJob(String(params.job_id)))}\n\n`, {
                headers: { 'Content-Type': 'text/event-stream' },
            });
        }),
        http.post('/api/jobs', async ({ request }) => {
            preparationRequests.push(await request.json());
            return HttpResponse.json(getMockedPrepareJob(), { status: 201 });
        }),
        http.get('/api/staged_datasets/{staged_dataset_id}', () => HttpResponse.json(stagedDatasetWithMetadata))
    );

    await page.goto('/projects');
    await page.getByRole('button', { name: 'Create from dataset' }).click();
    const dialog = importDatasetPage.getDialog();
    await dialog.getByRole('radio', { name: 'Upload file' }).press('ArrowRight');
    await expect(dialog.getByRole('radio', { name: 'Roboflow Universe' })).toBeChecked();
    await dialog.getByRole('radio', { name: 'Roboflow Universe' }).press('Tab');
    await expect(dialog.getByLabel('Workspace')).toBeFocused();
    await fillSource(dialog);

    const key = dialog.getByLabel('Private API key');
    await expect(key).toHaveAttribute('type', 'password');
    await dialog.getByLabel('Version').fill('0');
    await dialog.getByRole('button', { name: 'Download dataset' }).click();
    await expect(dialog.getByText('Enter a positive whole version number.')).toBeVisible();
    expect(stagingRequests).toEqual([]);
    await dialog.getByLabel('Version').fill('3');

    await key.press('Enter');
    await key.press('Enter');
    await expect(dialog.getByRole('status').filter({ hasText: 'Downloading dataset' })).toBeVisible();
    await expect(dialog.getByRole('progressbar', { name: 'Downloading dataset' })).not.toHaveAttribute(
        'aria-valuenow',
        /.+/
    );
    await dialog.getByRole('button', { name: 'Hide' }).click();
    await expect(dialog).toBeHidden();
    await page.getByRole('button', { name: 'View status' }).click();
    await expect(dialog.getByRole('status').filter({ hasText: 'Downloading dataset' })).toBeVisible();
    downloadDone = true;
    await expect.poll(() => preparationRequests.length).toBe(1);
    await expect(importDatasetPage.getPreparingStatus()).toBeVisible();
    preparationDone = true;
    await expect(dialog.getByLabel('Project name')).toBeVisible();
    await expect(dialog.getByRole('link', { name: sourceLabel })).toHaveAttribute(
        'href',
        'https://universe.roboflow.com/vision-lab/road-signs/dataset/3'
    );
    await dialog.getByRole('button', { name: 'Next' }).click();
    await expect(dialog.getByText('200 annotations')).toBeVisible();
    expect(stagingRequests).toEqual([
        {
            source,
            credentials: { api_key: apiKey },
        },
    ]);
    expect(preparationRequests).toEqual([
        { job_type: 'prepare_dataset_for_import', staged_dataset_id: STAGED_DATASET_ID },
    ]);
    const storedEntries = await page.evaluate(() => localStorage.getItem('import-dataset-as-new-project'));
    expect(storedEntries).toContain(STAGED_DATASET_ID);
    expect(storedEntries).not.toContain(apiKey);
});

test('advances an open import dialog when the status stream fails after hiding submission', async ({
    page,
    network,
    importDatasetPage,
}) => {
    const stagingResponse = Promise.withResolvers<void>();
    let streamAttempts = 0;
    let fallbackLookups = 0;

    network.use(
        http.post('/api/staged_datasets:from-provider', async () => {
            await stagingResponse.promise;
            return HttpResponse.json(stageJob, { status: 202 });
        }),
        http.get('/api/jobs/{job_id}/status', ({ params }) => {
            if (params.job_id === stageJob.job_id) {
                streamAttempts++;
                return new HttpResponse(': stream closed\n\n', { headers: { 'Content-Type': 'text/event-stream' } });
            }
            return new HttpResponse(`data: ${JSON.stringify(getMockedPrepareJob({ status: 'DONE' }))}\n\n`, {
                headers: { 'Content-Type': 'text/event-stream' },
            });
        }),
        http.get('/api/jobs/{job_id}', ({ params }) => {
            if (params.job_id === stageJob.job_id) {
                const isDone = streamAttempts >= 8 && ++fallbackLookups >= 2;
                return HttpResponse.json({ ...stageJob, status: isDone ? 'DONE' : 'RUNNING' });
            }
            return HttpResponse.json(getMockedPrepareJob({ status: 'DONE' }));
        }),
        http.post('/api/jobs', () => HttpResponse.json(getMockedPrepareJob(), { status: 201 })),
        http.get('/api/staged_datasets/{staged_dataset_id}', () => HttpResponse.json(stagedDatasetWithMetadata))
    );

    await page.goto('/projects');
    await page.getByRole('button', { name: 'Create from dataset' }).click();
    const dialog = importDatasetPage.getDialog();
    await dialog.getByRole('radio', { name: 'Roboflow Universe' }).click();
    await fillSource(dialog);
    await dialog.getByRole('button', { name: 'Download dataset' }).click();

    try {
        await dialog.getByRole('button', { name: 'Hide', exact: true }).click();
        await expect(dialog).toBeHidden();
    } finally {
        stagingResponse.resolve();
    }

    await page.getByRole('button', { name: 'View status' }).click();
    await expect(dialog.getByRole('status').filter({ hasText: 'Downloading dataset' })).toBeVisible();
    await expect(dialog.getByLabel('Project name')).toBeVisible({ timeout: 25000 });
    expect(fallbackLookups).toBeGreaterThanOrEqual(2);
});

test('blocks a classification dataset in an existing detection project', async ({
    page,
    network,
    importDatasetPage,
}) => {
    const project = getMockedProject({ task: { task_type: 'detection', exclusive_labels: false } });
    const preparationRequests: unknown[] = [];
    let downloadDone = false;
    const getJob = (jobId: string) =>
        jobId === stageJob.job_id
            ? { ...stageJob, status: downloadDone ? ('DONE' as const) : stageJob.status }
            : getMockedPrepareJob({ status: 'DONE' });
    network.use(
        http.get('/api/projects/{project_id}', () => HttpResponse.json(project)),
        http.post('/api/staged_datasets:from-provider', () => HttpResponse.json(stageJob, { status: 202 })),
        http.get('/api/jobs/{job_id}', ({ params }) => HttpResponse.json(getJob(String(params.job_id)))),
        http.get('/api/jobs/{job_id}/status', ({ params }) => {
            return new HttpResponse(`data: ${JSON.stringify(getJob(String(params.job_id)))}\n\n`, {
                headers: { 'Content-Type': 'text/event-stream' },
            });
        }),
        http.post('/api/jobs', async ({ request }) => {
            preparationRequests.push(await request.json());
            return HttpResponse.json(getMockedPrepareJob(), { status: 201 });
        }),
        http.get('/api/staged_datasets/{staged_dataset_id}', () =>
            HttpResponse.json({
                ...stagedDatasetWithMetadata,
                metadata: stagedDatasetWithMetadata.metadata && {
                    ...stagedDatasetWithMetadata.metadata,
                    annotation_type: 'label',
                },
            })
        )
    );

    await page.goto(`/projects/${project.id}/dataset`);
    await importDatasetPage.openImportDialog();
    const dialog = importDatasetPage.getDialog();
    await dialog.getByRole('radio', { name: 'Roboflow Universe' }).check();
    await fillSource(dialog);
    await dialog.getByRole('button', { name: 'Download dataset' }).click();
    await expect(dialog.getByRole('status').filter({ hasText: 'Downloading dataset' })).toBeVisible();
    downloadDone = true;
    await expect(dialog.getByRole('alert').filter({ hasText: 'incompatible' })).toBeVisible();
    await expect(dialog.getByRole('button', { name: 'Submit' })).toBeDisabled();
    expect(preparationRequests).toEqual([
        { job_type: 'prepare_dataset_for_import', staged_dataset_id: STAGED_DATASET_ID },
    ]);
});

test('reopens a failed download with an empty key and cancels a retry', async ({
    page,
    network,
    importDatasetPage,
}) => {
    const failed = getMockedProviderStagingJob({
        status: 'FAILED',
        message: 'Could not access the requested Roboflow dataset version',
    });
    const retry = getMockedProviderStagingJob({
        job_id: 'retry-job',
        metadata: { staged_dataset_id: 'retry-staged-dataset', source: { ...source, provider: 'roboflow_universe' } },
    });
    const cancelling = { ...retry, status: 'CANCELLING' as const };
    const cancelled = { ...retry, status: 'CANCELLED' as const };
    let requests = 0;
    let cancelRequests = 0;
    network.use(
        http.post('/api/staged_datasets:from-provider', () =>
            HttpResponse.json(++requests === 1 ? failed : retry, { status: 202 })
        ),
        http.get('/api/jobs/{job_id}', ({ params }) =>
            HttpResponse.json(params.job_id === failed.job_id ? failed : cancelRequests ? cancelling : retry)
        ),
        http.post('/api/jobs/{job_id}:cancel', () => {
            cancelRequests++;
            return HttpResponse.json(cancelling, { status: 202 });
        }),
        http.get('/api/jobs/{job_id}/status', async ({ params }) => {
            const job = params.job_id === failed.job_id ? failed : cancelRequests ? cancelled : retry;
            if (job === cancelled) {
                await delay(1000);
            }
            return new HttpResponse(`data: ${JSON.stringify(job)}\n\n`, {
                headers: { 'Content-Type': 'text/event-stream' },
            });
        })
    );

    await page.goto('/projects');
    await page.getByRole('button', { name: 'Create from dataset' }).click();
    const dialog = importDatasetPage.getDialog();
    await dialog.getByRole('radio', { name: 'Roboflow Universe' }).check();
    await fillSource(dialog);
    await dialog.getByRole('button', { name: 'Download dataset' }).click();
    await expect(dialog.getByText('Check your source and API key.')).toBeVisible();
    await dialog.getByRole('button', { name: 'Hide' }).click();
    await expect(dialog).toBeHidden();
    await page.getByRole('button', { name: 'Edit source' }).click();
    await expect(dialog.getByLabel('Workspace')).toHaveValue('vision-lab');
    await expect(dialog.getByLabel('Project', { exact: true })).toHaveValue('road-signs');
    await expect(dialog.getByLabel('Version')).toHaveValue('3');
    await expect(dialog.getByLabel('Private API key')).toBeFocused();
    await expect(dialog.getByLabel('Private API key')).toHaveValue('');
    await dialog.getByLabel('Private API key').fill(apiKey);
    await dialog.getByRole('button', { name: 'Download dataset' }).click();
    await expect(dialog.getByRole('status').filter({ hasText: 'Downloading dataset' })).toBeVisible();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(dialog.getByRole('button', { name: 'Cancelling…' })).toBeDisabled();
    await expect(dialog.getByText('Cancelled', { exact: true })).toBeVisible();
    expect(cancelRequests).toBe(1);
});
