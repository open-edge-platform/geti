// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { AnnotationDTO } from '@/api/types';
import { expect } from '@playwright/test';
import { getMockedProject } from 'mocks/mock-project';
import { HttpResponse } from 'msw';

import { http, test } from '../../fixtures';
import { candyBinaryHandler, redLabel } from '../annotator-fixtures';

// Matches the size of `candy.png` and of the default mocked media item.
const IMAGE_SIZE = { width: 1000, height: 750 };
const EMBEDDING_BYTES = 256 * 64 * 64 * Float32Array.BYTES_PER_ELEMENT;

// The real decoder still returns a blob around the prompt point for an all-zero embedding,
// so the test exercises the whole worker + decoder pipeline without a binary fixture.
const buildEmbeddingPayload = ({ width, height }: typeof IMAGE_SIZE): ArrayBuffer => {
    const scale = 1024 / Math.max(width, height);
    const header = new TextEncoder().encode(
        JSON.stringify({
            __metadata__: {
                original_width: String(width),
                original_height: String(height),
                new_width: String(Math.ceil(width * scale)),
                new_height: String(Math.ceil(height * scale)),
            },
            image_embeddings: { dtype: 'F32', shape: [1, 256, 64, 64], data_offsets: [0, EMBEDDING_BYTES] },
        })
    );

    const payload = new ArrayBuffer(8 + header.byteLength + EMBEDDING_BYTES);
    new DataView(payload).setBigUint64(0, BigInt(header.byteLength), true);
    new Uint8Array(payload, 8, header.byteLength).set(header);

    return payload;
};

const isPointInShape = (shape: AnnotationDTO['shape'], { x, y }: { x: number; y: number }) => {
    if (shape.type === 'rectangle') {
        return x >= shape.x && x <= shape.x + shape.width && y >= shape.y && y <= shape.y + shape.height;
    }

    if (shape.type === 'polygon') {
        const points = shape.points;
        let inside = false;

        for (let index = 0, previous = points.length - 1; index < points.length; previous = index++) {
            const currentPoint = points[index];
            const previousPoint = points[previous];
            const intersects =
                currentPoint.y > y !== previousPoint.y > y &&
                x <
                    ((previousPoint.x - currentPoint.x) * (y - currentPoint.y)) / (previousPoint.y - currentPoint.y) +
                        currentPoint.x;

            if (intersects) inside = !inside;
        }

        return inside;
    }

    return false;
};

const getMockedSamProject = (taskType: 'detection' | 'instance_segmentation') =>
    getMockedProject({
        id: `sam-${taskType}`,
        task: { exclusive_labels: true, task_type: taskType, labels: [redLabel] },
    });

const embeddingHandler = http.get('/api/projects/{project_id}/dataset/media/{media_id}/embeddings', () =>
    HttpResponse.arrayBuffer(buildEmbeddingPayload(IMAGE_SIZE), {
        headers: { 'Content-Type': 'application/octet-stream' },
    })
);

const CASES = [
    { taskType: 'detection', shapeType: 'rectangle', annotationLabel: 'annotation rect' },
    { taskType: 'instance_segmentation', shapeType: 'polygon', annotationLabel: 'annotation polygon' },
] as const;

test.describe('Segment anything tool', () => {
    for (const { taskType, shapeType, annotationLabel } of CASES) {
        test(`${taskType}: hovering previews a ${shapeType} and clicking adds it`, async ({
            network,
            annotatorPage,
            segmentAnythingTool,
        }) => {
            const project = getMockedSamProject(taskType);
            const prompt = { x: 500, y: 375 };

            network.use(
                http.get('/api/projects/{project_id}', () => HttpResponse.json(project)),
                candyBinaryHandler,
                embeddingHandler,
                http.post('/api/projects/{project_id}/dataset/media/{media_id}/annotations', async ({ request }) => {
                    const body = (await request.json()) as { annotations: AnnotationDTO[] };

                    return HttpResponse.json(
                        { annotations: body.annotations, user_reviewed: true, subset: 'training' },
                        { status: 201 }
                    );
                })
            );

            await annotatorPage.goto(project.id, 'item-1');

            await test.step('Select the tool and wait for the model', async () => {
                await segmentAnythingTool.selectTool();
            });

            await test.step('Hover over the image and click to accept the preview', async () => {
                await segmentAnythingTool.hoverAndAccept(prompt.x, prompt.y);

                await expect(async () => {
                    expect(await annotatorPage.getAnnotationsListItems(annotationLabel)).toHaveLength(1);
                }).toPass();
            });

            await test.step('Submit the annotation around the prompt point', async () => {
                const response = await annotatorPage.submitAndWaitForSave();
                const { annotations } = response.request().postDataJSON() as { annotations: AnnotationDTO[] };

                expect(annotations).toHaveLength(1);
                expect(annotations[0].shape.type).toBe(shapeType);
                expect(annotations[0].labels).toEqual([{ id: redLabel.id }]);
                expect(isPointInShape(annotations[0].shape, prompt)).toBe(true);
            });
        });
    }

    test('refines the preview with included and excluded points', async ({
        page,
        network,
        annotatorPage,
        segmentAnythingTool,
    }) => {
        const project = getMockedSamProject('instance_segmentation');

        network.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(project)),
            candyBinaryHandler,
            embeddingHandler
        );

        await annotatorPage.goto(project.id, 'item-1');
        await segmentAnythingTool.selectTool();

        const positivePoints = segmentAnythingTool.getPositivePoints();
        const negativePoints = segmentAnythingTool.getNegativePoints();
        const preview = segmentAnythingTool.getPreview();

        await expect(annotatorPage.getToolOptions()).toContainText('Shift + click to include an area');

        await test.step('Shift + click includes an area and Alt + click excludes one', async () => {
            await segmentAnythingTool.addPoint(500, 375, 'Shift');
            await segmentAnythingTool.addPoint(200, 200, 'Alt');

            await expect(positivePoints).toHaveCount(1);
            await expect(negativePoints).toHaveCount(1);
            await expect(preview).toBeVisible({ timeout: 15_000 });

            // Points keep a fixed on-screen size (2 * 5px radius + 1.5px stroke) regardless of the zoom level.
            const pointBox = await positivePoints.boundingBox();
            expect(pointBox?.width).toBeCloseTo(11.5, 0);
        });

        await test.step('Clicking on an existing point removes it', async () => {
            await segmentAnythingTool.addPoint(200, 200, 'Alt');

            await expect(negativePoints).toHaveCount(0);
            await expect(positivePoints).toHaveCount(1);
        });

        await test.step('Escape clears the points without closing the annotator', async () => {
            await page.keyboard.press('Escape');

            await expect(positivePoints).toHaveCount(0);
            await expect(segmentAnythingTool.getCanvas()).toBeVisible();
            expect(await annotatorPage.getAnnotationsListItems('annotation polygon')).toHaveLength(0);
        });

        await test.step('A plain click creates the annotation from the points', async () => {
            await segmentAnythingTool.addPoint(500, 375, 'Shift');
            await expect(preview).toBeVisible({ timeout: 15_000 });

            await page.mouse.down();
            await page.mouse.up();

            await expect(positivePoints).toHaveCount(0);
            await expect(async () => {
                expect(await annotatorPage.getAnnotationsListItems('annotation polygon')).toHaveLength(1);
            }).toPass();
        });
    });

    test('shows an error when the image embedding cannot be fetched', async ({
        page,
        network,
        annotatorPage,
        segmentAnythingTool,
    }) => {
        const project = getMockedSamProject('instance_segmentation');

        network.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(project)),
            candyBinaryHandler,
            http.get(
                '/api/projects/{project_id}/dataset/media/{media_id}/embeddings',
                () => new HttpResponse(null, { status: 404 })
            )
        );

        await annotatorPage.goto(project.id, 'item-1');
        await segmentAnythingTool.getTool().click();

        // Client errors are not retried, so the error shows up without the retry back-off.
        await expect(
            page.getByText(/Error in Segment Anything tool: Could not fetch the image embedding \(404/)
        ).toBeVisible({ timeout: 5_000 });
    });

    test('downloads SAM binaries once without HTTP cache and keeps the worker alive across dataset navigation', async ({
        page,
        context,
        network,
        annotatorPage,
        segmentAnythingTool,
    }) => {
        const project = getMockedSamProject('detection');

        network.use(
            http.get('/api/projects/{project_id}', () => HttpResponse.json(project)),
            candyBinaryHandler,
            embeddingHandler
        );

        // Simulate origins where the browser HTTP cache does not store responses (e.g. Chromium on self-signed HTTPS).
        const cdp = await context.newCDPSession(page);
        await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });

        const assetRequests: string[] = [];
        page.on('request', (request) => {
            const pathname = new URL(request.url()).pathname;

            if (/(?:\/(?:opencv|ort)\/|\.decoder\.[0-9a-f]{10}\.onnx$)/.test(pathname)) {
                assetRequests.push(pathname);
            }
        });

        await annotatorPage.goto(project.id, 'item-1');
        await segmentAnythingTool.selectTool();

        // Each SAM binary is fingerprinted and downloaded only once — not once for prefetch and again for init.
        const ortWasmRequests = assetRequests.filter((p) =>
            /\/ort\/ort-wasm-simd-threaded\.jsep\.[0-9a-f]{10}\.wasm$/.test(p)
        );
        const decoderRequests = assetRequests.filter((p) => /\.decoder\.[0-9a-f]{10}\.onnx$/.test(p));
        const opencvRequests = assetRequests.filter((p) => /\/opencv\/opencv\.[0-9a-f]{10}\.js$/.test(p));

        expect(ortWasmRequests).toHaveLength(1);
        expect(decoderRequests).toHaveLength(1);
        expect(opencvRequests.length).toBeGreaterThanOrEqual(1);

        // Leave the dataset section (Models) and return: the worker stays alive without re-downloading assets.
        assetRequests.length = 0;

        await page.getByRole('dialog', { name: 'Annotator' }).getByRole('button', { name: 'Close' }).click();
        await page.getByRole('tab', { name: 'Models' }).click();
        await page.getByRole('tab', { name: 'Dataset', exact: true }).click();
        await page.getByRole('button', { name: 'Annotate' }).click();

        await segmentAnythingTool.selectTool();
        await segmentAnythingTool.hoverAndAccept(500, 375);

        expect(assetRequests).toEqual([]);
    });
});
