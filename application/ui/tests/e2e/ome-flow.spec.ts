// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { stat } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { expect, test } from './fixtures';

const TIMEOUTS = {
    mediaUploaded: 1000 * 60,
    mediaLoaded: 1000 * 30,
};

const dirname = path.dirname(fileURLToPath(import.meta.url));
// 2 Z x 3 C x 2 T, 48x32 uint16 OME-TIFF fixture shared with the backend test suite.
const OME_TIFF_PATH = path.resolve(dirname, '../../../backend/tests/assets/ome/xyczt.ome.tiff');

test.describe('OME-TIFF flow E2E', () => {
    const projectName = `E2E OME - ${new Date().toISOString().replace(/[:.]/g, '-')}`;

    test.afterEach(async ({ projectPage }) => {
        await test.step('Delete project', async () => {
            await projectPage.gotoList();
            await projectPage.waitForProjectList();

            if (!(await projectPage.getProjectCard(projectName).isVisible())) {
                return;
            }

            await projectPage.openProjectMenu(projectName);
            await projectPage.clickDeleteMenuAction();
            await projectPage.confirmDeleteProject();

            await expect(projectPage.getProjectCard(projectName)).toBeHidden();
        });
    });

    test('Uploads, inspects, downloads, adjusts channels, and annotates an OME-TIFF image', async ({
        projectPage,
        datasetPage,
        annotatorPage,
        boundingBoxTool,
        page,
    }, testInfo) => {
        await test.step('Create detection project and upload OME-TIFF', async () => {
            await projectPage.gotoList();
            await projectPage.getCreateNewProjectButton().click();
            await projectPage.fillProjectForm({
                name: projectName,
                task: 'detection',
                labelNames: ['cell', 'nucleus'],
            });
            await projectPage.getCreateProjectButton().click();
            await expect(page).toHaveURL(/dataset/);

            await datasetPage.uploadFiles([OME_TIFF_PATH]);
            await expect(datasetPage.getUploadFinishedText(1)).toBeVisible({ timeout: TIMEOUTS.mediaUploaded });

            const tile = datasetPage.getMediaGrid().getByRole('option').first();
            await expect(tile.getByText('OME', { exact: true })).toBeVisible();
        });

        await test.step('Verify single-file OME download and initial media details', async () => {
            const tile = datasetPage.getMediaGrid().getByRole('option').first();

            await tile.getByRole('button', { name: 'Media actions' }).click();
            const menu = page.getByRole('menu', { name: 'Media actions' });
            const downloadItem = menu.getByRole('menuitem', { name: 'Download' });
            await expect(downloadItem).toBeVisible();

            const downloadPromise = page.waitForEvent('download');
            await downloadItem.click();
            const download = await downloadPromise;
            const downloadPath = testInfo.outputPath(download.suggestedFilename());
            await download.saveAs(downloadPath);

            expect(download.suggestedFilename()).toBe('xyczt.ome.tiff');
            expect((await stat(downloadPath)).size).toBeGreaterThan(0);

            await tile.getByRole('button', { name: 'Details' }).click();
            const details = page.getByRole('dialog', { name: 'Details' });
            await expect(details).toMatchAriaSnapshot(`
                - term: Media type
                - definition: OME image
                - term: Dimensions
                - definition: "Z: 2, C: 3, T: 2"
                - term: Pixel type
                - definition: uint16
                - term: Annotated planes
                - definition: "0"
                - term: Annotations
                - definition: "0"
                - term: Unique labels
                - definition: "0"
            `);
            await details.getByRole('button', { name: 'Close' }).click();
            await expect(details).toBeHidden();
        });

        await test.step('Edit and reset channels, then annotate two OME planes', async () => {
            await datasetPage.openAnnotator();
            await annotatorPage.waitForMediaLoaded(TIMEOUTS.mediaLoaded);
            await expect(annotatorPage.getMediaCanvasLoading()).toBeHidden();

            const zSlider = page.getByRole('slider', { name: 'Z slice' });
            const tSlider = page.getByRole('slider', { name: 'Time point' });
            await expect(zSlider).toHaveValue('0');
            await expect(tSlider).toHaveValue('0');

            await page.getByRole('button', { name: 'Channels' }).click();
            const channelsDialog = page.getByRole('dialog', { name: 'Channels' });
            const resetButton = channelsDialog.getByRole('button', { name: 'Reset to defaults' });
            const firstChannelSwitch = channelsDialog.getByRole('switch').first();
            await expect(resetButton).toBeDisabled();
            await expect(firstChannelSwitch).toBeChecked();

            const putChannelViewPromise = page.waitForResponse(
                (response) =>
                    response.request().method() === 'PUT' && new URL(response.url()).pathname.endsWith('/channel-view')
            );
            await firstChannelSwitch.click();
            expect((await putChannelViewPromise).ok()).toBe(true);
            await expect(resetButton).toBeEnabled();

            const deleteChannelViewPromise = page.waitForResponse(
                (response) =>
                    response.request().method() === 'DELETE' &&
                    new URL(response.url()).pathname.endsWith('/channel-view')
            );
            await resetButton.click();
            expect((await deleteChannelViewPromise).ok()).toBe(true);
            await expect(firstChannelSwitch).toBeChecked();
            await expect(resetButton).toBeDisabled();
            await channelsDialog.press('Escape');
            await expect(channelsDialog).toBeHidden();

            // Annotate plane (z=0, t=0) and confirm automatic advance to (z=1, t=0).
            await boundingBoxTool.selectTool();
            await boundingBoxTool.drawBoundingBox({ x: 6, y: 6, width: 24, height: 16 });
            expect((await annotatorPage.submitAndWaitForSave()).ok()).toBe(true);

            await expect(zSlider).toHaveValue('1');
            await annotatorPage.waitForMediaLoaded(TIMEOUTS.mediaLoaded);
            await expect(annotatorPage.getMediaCanvasLoading()).toBeHidden();

            // Annotate plane (z=1, t=0).
            await boundingBoxTool.selectTool();
            await boundingBoxTool.drawBoundingBox({ x: 10, y: 8, width: 20, height: 14 });
            expect((await annotatorPage.submitAndWaitForSave()).ok()).toBe(true);

            await annotatorPage.close();
        });

        await test.step('Verify updated media details and dataset statistics', async () => {
            const tile = datasetPage.getMediaGrid().getByRole('option').first();
            await tile.getByRole('button', { name: 'Details' }).click();
            const details = page.getByRole('dialog', { name: 'Details' });

            await expect(details).toMatchAriaSnapshot(`
                - term: Annotated planes
                - definition: "2"
                - term: Annotations
                - definition: "2"
                - term: Unique labels
                - definition: "1"
            `);
            await details.getByRole('button', { name: 'Close' }).click();
            await expect(details).toBeHidden();

            await page.getByRole('button', { name: 'dataset statistics' }).click();
            const statisticsDialog = page.getByRole('dialog', { name: 'Dataset Statistics' });

            await expect(
                statisticsDialog.getByRole('group', { name: 'Number of media' }).getByText('OME', { exact: true })
            ).toBeVisible();
            await expect(statisticsDialog.getByRole('group', { name: 'Annotated OME / planes' })).toMatchAriaSnapshot(`
                - group "Annotated OME / planes":
                  - heading "Annotated OME / planes" [level=3]
                  - separator
                  - text: "OME: 1 Planes: 2"
            `);
        });
    });
});
