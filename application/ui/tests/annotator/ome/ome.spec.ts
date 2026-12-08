// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { AnnotationDTO, MediaListPredictionRequest, OmeChannelSetting, PredictionDTO } from '@/api/types';
import { expect } from '@playwright/test';
import { getMockedOmeImage } from 'mocks/mock-media';
import { getMockedModel } from 'mocks/mock-model';
import { getMockedVariant } from 'mocks/mock-model-variant';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';
import { HttpResponse } from 'msw';

import { http, test } from '../../fixtures';
import { blueLabel, mockedDetectionProject, redLabel } from '../annotator-fixtures';

const omeImage = getMockedOmeImage({
    id: 'ome-1',
    name: 'cells',
    format: 'ome.tiff',
    width: 1024,
    height: 768,
    size_z: 3,
    size_c: 2,
    size_t: 2,
    is_multi_file: false,
    annotation_status: { has_annotations: false, annotated_ome_planes: 0 },
});

const defaultChannels: OmeChannelSetting[] = [
    { channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2400 },
    { channel: 1, color: '#27C46A', enabled: true, window_min: 200, window_max: 3000 },
];

const omeMetadata = getMockedOmeImageMetadata({
    size_x: omeImage.width,
    size_y: omeImage.height,
    size_z: omeImage.size_z,
    size_c: omeImage.size_c,
    size_t: omeImage.size_t,
    channels: [
        { index: 0, name: 'DAPI', color: '#3B6CFF', window: { min: 0, max: 4095, start: 0, end: 4095 } },
        { index: 1, name: 'GFP', color: '#27C46A', window: { min: 0, max: 4095, start: 0, end: 4095 } },
    ],
});

const getPlaneKey = (z: number, t: number) => `${z}:${t}`;

test.describe('Annotator OME image', () => {
    let planeAnnotations: Record<string, AnnotationDTO[]>;
    let channelView: { is_default: boolean; settings: OmeChannelSetting[] };
    let submittedPlanes: Array<{ z: number; t: number; annotations: AnnotationDTO[] }>;

    test.beforeEach(async ({ network }) => {
        planeAnnotations = {};
        channelView = { is_default: true, settings: defaultChannels };
        submittedPlanes = [];

        const getCurrentOmeImage = () => {
            const annotatedPlanes = Object.keys(planeAnnotations).length;

            return {
                ...omeImage,
                annotation_status: {
                    has_annotations: annotatedPlanes > 0,
                    annotated_ome_planes: annotatedPlanes,
                },
            };
        };

        network.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(mockedDetectionProject)),
            http.get('/api/projects', () => HttpResponse.json([mockedDetectionProject])),
            http.get('/api/projects/{project_id}/dataset/media', () =>
                HttpResponse.json({
                    items: [getCurrentOmeImage()],
                    pagination: { offset: 0, limit: 40, count: 1, total: 1 },
                })
            ),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}', () =>
                HttpResponse.json(getCurrentOmeImage())
            ),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/ome', () => HttpResponse.json(omeMetadata)),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () =>
                HttpResponse.json(channelView)
            ),
            http.put('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', async ({ request }) => {
                const body = await request.json();
                channelView = { is_default: false, settings: body.settings };

                return HttpResponse.json(channelView);
            }),
            http.delete('/api/projects/{project_id}/dataset/media/{media_id}/channel-view', () => {
                channelView = { is_default: true, settings: defaultChannels };

                return HttpResponse.json(channelView);
            }),
            http.get('/api/projects/{project_id}/dataset/media/{media_id}/annotations', ({ request }) => {
                const params = new URL(request.url).searchParams;
                const key = getPlaneKey(Number(params.get('z') ?? '0'), Number(params.get('t') ?? '0'));

                if (!(key in planeAnnotations)) {
                    return HttpResponse.json(
                        // @ts-expect-error Only the detail message is read on 404
                        { detail: 'Media has not been annotated yet' },
                        { status: 404 }
                    );
                }

                return HttpResponse.json({
                    annotations: planeAnnotations[key],
                    user_reviewed: true,
                    subset: 'unassigned',
                });
            }),
            http.post('/api/projects/{project_id}/dataset/media/{media_id}/annotations', async ({ request }) => {
                const params = new URL(request.url).searchParams;
                const z = Number(params.get('z') ?? '0');
                const t = Number(params.get('t') ?? '0');
                const body = (await request.json()) as { annotations: AnnotationDTO[] };

                planeAnnotations[getPlaneKey(z, t)] = body.annotations;
                submittedPlanes.push({ z, t, annotations: body.annotations });

                return HttpResponse.json(
                    { annotations: body.annotations, user_reviewed: true, subset: 'unassigned' },
                    { status: 201 }
                );
            })
        );
    });

    test('scrubs Z/T planes, edits and resets channels, and saves annotations per plane', async ({
        page,
        datasetPage,
        annotatorPage,
        boundingBoxTool,
    }) => {
        await datasetPage.goto(mockedDetectionProject.id);
        await datasetPage.openAnnotator();
        await annotatorPage.waitForMediaLoaded();

        const zSlider = page.getByRole('slider', { name: 'Z slice' });
        const tSlider = page.getByRole('slider', { name: 'Time point' });
        const canvasImage = page.getByTestId('media-canvas').locator('img');

        await expect(zSlider).toHaveValue('0');
        await expect(tSlider).toHaveValue('0');
        await expect(canvasImage).toHaveAttribute(
            'src',
            /\/render\?z=0&t=0&level=0&c=0%7C100%3A2400%243B6CFF%2C1%7C200%3A3000%2427C46A/
        );

        await test.step('Edits and resets OME channel view settings', async () => {
            await page.getByRole('button', { name: 'Channels' }).click();
            const channelsDialog = page.getByRole('dialog', { name: 'Channels' });
            const resetButton = channelsDialog.getByRole('button', { name: 'Reset to defaults' });
            const gfpSwitch = channelsDialog.getByRole('switch', { name: 'GFP' });

            await expect(resetButton).toBeDisabled();
            await expect(gfpSwitch).toBeChecked();

            await gfpSwitch.click();
            await expect(gfpSwitch).not.toBeChecked();
            await expect(resetButton).toBeEnabled();
            await expect(canvasImage).toHaveAttribute('src', /c=0%7C100%3A2400%243B6CFF$/);

            await resetButton.click();
            await expect(gfpSwitch).toBeChecked();
            await expect(resetButton).toBeDisabled();
            await expect(canvasImage).toHaveAttribute('src', /c=0%7C100%3A2400%243B6CFF%2C1%7C200%3A3000%2427C46A$/);

            await channelsDialog.press('Escape');
            await expect(channelsDialog).toBeHidden();
        });

        await test.step('Annotates plane (z=0, t=0) and advances to next Z plane', async () => {
            await boundingBoxTool.selectTool();
            await boundingBoxTool.drawBoundingBox({ x: 120, y: 120, width: 220, height: 180 });
            expect(await annotatorPage.getAnnotationsListItems('annotation rect')).toHaveLength(1);

            const saveResponse = await annotatorPage.submitAndWaitForSave();
            expect(saveResponse.ok()).toBe(true);

            expect(submittedPlanes).toHaveLength(1);
            expect(submittedPlanes[0]).toMatchObject({ z: 0, t: 0 });
            expect(submittedPlanes[0].annotations[0].labels).toEqual([{ id: redLabel.id }]);

            await expect(zSlider).toHaveValue('1');
            await expect(tSlider).toHaveValue('0');
            await annotatorPage.waitForMediaLoaded();
            await expect(canvasImage).toHaveAttribute('src', /\/render\?z=1&t=0&/);
            expect(await annotatorPage.getAnnotationsListItems('annotation rect')).toHaveLength(0);
        });

        await test.step('Switches T plane, annotates (z=1, t=1), and verifies (z=0, t=0) persists', async () => {
            await tSlider.focus();
            await page.keyboard.press('ArrowRight');
            await expect(tSlider).toHaveValue('1');
            await annotatorPage.waitForMediaLoaded();
            await expect(canvasImage).toHaveAttribute('src', /\/render\?z=1&t=1&/);

            await boundingBoxTool.selectTool();
            await boundingBoxTool.drawBoundingBox({ x: 300, y: 200, width: 200, height: 160 });
            const saveResponse = await annotatorPage.submitAndWaitForSave();
            expect(saveResponse.ok()).toBe(true);

            expect(submittedPlanes).toHaveLength(2);
            expect(submittedPlanes[1]).toMatchObject({ z: 1, t: 1 });

            // Scrub back to (z=0, t=0) and confirm its saved annotation reloads.
            await zSlider.focus();
            await page.keyboard.press('Home');
            await tSlider.focus();
            await page.keyboard.press('Home');

            await expect(zSlider).toHaveValue('0');
            await expect(tSlider).toHaveValue('0');
            await expect.poll(() => annotatorPage.getAnnotationsListItems('annotation rect')).toHaveLength(1);
        });
    });

    test('requests predictions per OME plane_range and allows editing them', async ({
        page,
        datasetPage,
        annotatorPage,
        network,
    }) => {
        const predictRequests: MediaListPredictionRequest[] = [];
        const predictionForPlane = (z: number): PredictionDTO => ({
            shape: { type: 'rectangle', x: 80 + z * 120, y: 80, width: 200, height: 160 },
            labels: [{ id: blueLabel.id }],
            confidences: [0.92],
        });

        network.use(
            http.get('/api/projects/{project_id}/models', () =>
                HttpResponse.json([getMockedModel({ variants: [getMockedVariant({})] })])
            ),
            http.post('/api/projects/{project_id}/dataset/media:predict', async ({ request }) => {
                const body = await request.json();
                predictRequests.push(body);
                const planeRange = body.media[0]?.plane_range;
                const z = planeRange?.z?.start ?? 0;
                const t = planeRange?.t?.start ?? 0;

                return HttpResponse.json({
                    predictions: [
                        {
                            media: { id: omeImage.id, z_index: z, t_index: t },
                            prediction: [predictionForPlane(z)],
                        },
                    ],
                });
            })
        );

        await datasetPage.goto(mockedDetectionProject.id);
        await datasetPage.openAnnotator();
        await annotatorPage.waitForMediaLoaded();

        await annotatorPage.openPredictionMode();

        await expect
            .poll(() =>
                predictRequests.some((body) =>
                    body.media.some(
                        (item) =>
                            item.media_id === omeImage.id &&
                            item.plane_range?.z?.start === 0 &&
                            item.plane_range?.t?.start === 0
                    )
                )
            )
            .toBe(true);
        await expect.poll(() => annotatorPage.getAnnotationsListItems('prediction rect')).toHaveLength(1);

        const zSlider = page.getByRole('slider', { name: 'Z slice' });
        await zSlider.focus();
        await page.keyboard.press('ArrowRight');
        await expect(zSlider).toHaveValue('1');

        await expect
            .poll(() =>
                predictRequests.some((body) =>
                    body.media.some(
                        (item) =>
                            item.media_id === omeImage.id &&
                            item.plane_range?.z?.start === 1 &&
                            item.plane_range?.t?.start === 0
                    )
                )
            )
            .toBe(true);
        await expect.poll(() => annotatorPage.getAnnotationsListItems('prediction rect')).toHaveLength(1);

        await annotatorPage.editPrediction();
        await expect(annotatorPage.getAnnotatorMode('annotation')).toHaveAttribute('aria-pressed', 'true');
        await expect.poll(() => annotatorPage.getAnnotationsListItems('annotation rect')).toHaveLength(1);
    });
});
