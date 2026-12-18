// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Polygon, Rect, RegionOfInterest } from '../../../../shared/types';
import {
    convertRectToShape,
    convertToolMatchesToGetiMatches,
    DEFAULT_CONFIDENCE_THRESHOLD,
    filterSSIMResults,
    getExistingRects,
    guessNumberOfItemsThreshold,
    MAX_NUMBER_ITEMS,
    toToolRunSSIMProps,
    type SSIMMatch,
} from './utils';

const imageBounds: RegionOfInterest = { x: 0, y: 0, width: 1000, height: 1000 };

const rect = (x: number, y: number, width = 10, height = 10): Rect => ({ type: 'rectangle', x, y, width, height });

const match = (shape: Rect, confidence: number): SSIMMatch => ({ shape, confidence });

describe('SSIM utils', () => {
    describe('getExistingRects', () => {
        it('converts polygons to their bounding rect and skips full-image annotations', () => {
            const polygon: Polygon = {
                type: 'polygon',
                points: [
                    { x: 10, y: 20 },
                    { x: 30, y: 25 },
                    { x: 15, y: 50 },
                ],
            };

            expect(getExistingRects([rect(1, 2), polygon, { type: 'full_image' }])).toEqual([
                rect(1, 2),
                rect(10, 20, 20, 30),
            ]);
        });
    });

    describe('toToolRunSSIMProps', () => {
        it('converts the template and existing annotations to smart-tools rects', () => {
            const imageData = { width: 100, height: 100 } as ImageData;

            expect(
                toToolRunSSIMProps({
                    imageData,
                    roi: { x: 0, y: 0, width: 100, height: 100 },
                    template: rect(5, 5, 20, 20),
                    existingAnnotations: [rect(60, 60), { type: 'full_image' }],
                    autoMergeDuplicates: true,
                })
            ).toEqual({
                imageData,
                roi: { x: 0, y: 0, width: 100, height: 100 },
                template: { x: 5, y: 5, width: 20, height: 20, shapeType: 'rect' },
                existingAnnotations: [{ x: 60, y: 60, width: 10, height: 10, shapeType: 'rect' }],
                autoMergeDuplicates: true,
                shapeType: 'rect',
            });
        });

        it('scales template and existing annotations into imageData space when rendered at a lower resolution', () => {
            const imageData = { width: 2000, height: 1500 } as ImageData;

            expect(
                toToolRunSSIMProps({
                    imageData,
                    roi: { x: 0, y: 0, width: 4000, height: 3000 },
                    template: rect(400, 300, 200, 150),
                    existingAnnotations: [rect(1000, 600, 100, 100)],
                    autoMergeDuplicates: true,
                })
            ).toEqual({
                imageData,
                roi: { x: 0, y: 0, width: 2000, height: 1500 },
                template: { x: 200, y: 150, width: 100, height: 75, shapeType: 'rect' },
                existingAnnotations: [{ x: 500, y: 300, width: 50, height: 50, shapeType: 'rect' }],
                autoMergeDuplicates: true,
                shapeType: 'rect',
            });
        });

        it('narrows the search ROI around small templates so they stay valid after SSIM downscaling', () => {
            const imageData = { width: 2048, height: 2048 } as ImageData;

            const props = toToolRunSSIMProps({
                imageData,
                roi: { x: 0, y: 0, width: 2048, height: 2048 },
                template: rect(500, 600, 8, 8),
                existingAnnotations: [],
                autoMergeDuplicates: true,
            });

            expect(props.roi).toEqual({ x: 254, y: 354, width: 500, height: 500 });
            expect(props.template).toEqual({ x: 246, y: 246, width: 8, height: 8, shapeType: 'rect' });
        });

        it('clamps narrowed search ROIs to image edges while keeping the template inside', () => {
            const imageData = { width: 2048, height: 2048 } as ImageData;
            const roi = { x: 0, y: 0, width: 2048, height: 2048 };

            const topLeft = toToolRunSSIMProps({
                imageData,
                roi,
                template: rect(2, 4, 8, 8),
                existingAnnotations: [],
                autoMergeDuplicates: true,
            });
            expect(topLeft.roi).toEqual({ x: 0, y: 0, width: 500, height: 500 });
            expect(topLeft.template).toEqual({ x: 2, y: 4, width: 8, height: 8, shapeType: 'rect' });

            const bottomRight = toToolRunSSIMProps({
                imageData,
                roi,
                template: rect(2040, 2040, 8, 8),
                existingAnnotations: [],
                autoMergeDuplicates: true,
            });
            expect(bottomRight.roi).toEqual({ x: 1548, y: 1548, width: 500, height: 500 });
            expect(bottomRight.template).toEqual({ x: 492, y: 492, width: 8, height: 8, shapeType: 'rect' });
        });

        it('only narrows axes where the template is too small for the full image', () => {
            const imageData = { width: 2048, height: 2048 } as ImageData;

            const props = toToolRunSSIMProps({
                imageData,
                roi: { x: 0, y: 0, width: 2048, height: 2048 },
                template: rect(500, 600, 8, 100),
                existingAnnotations: [],
                autoMergeDuplicates: true,
            });

            expect(props.roi).toEqual({ x: 254, y: 0, width: 500, height: 2048 });
            expect(props.template).toEqual({ x: 246, y: 600, width: 8, height: 100, shapeType: 'rect' });
        });
    });

    describe('convertToolMatchesToGetiMatches', () => {
        it('converts smart-tools rects to Geti rectangles and keeps the confidence', () => {
            expect(
                convertToolMatchesToGetiMatches([
                    { shape: { x: 1, y: 2, width: 3, height: 4, shapeType: 'rect' }, confidence: 0.8 },
                ])
            ).toEqual([match(rect(1, 2, 3, 4), 0.8)]);
        });

        it('scales matches back to media coordinates when source and target dimensions differ', () => {
            expect(
                convertToolMatchesToGetiMatches(
                    [{ shape: { x: 600, y: 450, width: 100, height: 75, shapeType: 'rect' }, confidence: 0.9 }],
                    { width: 2000, height: 1500 },
                    { width: 4000, height: 3000 }
                )
            ).toEqual([match(rect(1200, 900, 200, 150), 0.9)]);
        });
    });

    describe('filterSSIMResults', () => {
        const template = rect(0, 0);

        it('always keeps the template first', () => {
            expect(filterSSIMResults(imageBounds, [], template, [])).toEqual([match(template, 1)]);
        });

        it('drops matches that overlap the template, accepted matches or existing annotations', () => {
            const overlapsTemplate = match(rect(1, 1), 0.99);
            const accepted = match(rect(100, 100), 0.98);
            const overlapsAccepted = match(rect(101, 101), 0.97);
            const overlapsExisting = match(rect(501, 501), 0.96);
            const separate = match(rect(300, 300), 0.95);

            expect(
                filterSSIMResults(
                    imageBounds,
                    [overlapsTemplate, accepted, overlapsAccepted, overlapsExisting, separate],
                    template,
                    [rect(500, 500)]
                )
            ).toEqual([match(template, 1), accepted, separate]);
        });

        it('clamps matches that extend past the image', () => {
            const outside = match(rect(995, 995), 0.99);

            expect(filterSSIMResults(imageBounds, [outside], template, [])).toEqual([
                match(template, 1),
                match(rect(995, 995, 5, 5), 0.99),
            ]);
        });

        it(`caps the result at ${MAX_NUMBER_ITEMS} items, template included`, () => {
            const matches = Array.from({ length: MAX_NUMBER_ITEMS + 10 }, (_, index) =>
                match(rect((index % 50) * 20, 20 + Math.floor(index / 50) * 20), 0.99)
            );

            expect(filterSSIMResults(imageBounds, matches, template, [])).toHaveLength(MAX_NUMBER_ITEMS);
        });
    });

    describe('guessNumberOfItemsThreshold', () => {
        it(`counts the leading matches with a confidence of at least ${DEFAULT_CONFIDENCE_THRESHOLD}`, () => {
            const matches = [match(rect(0, 0), 1), match(rect(0, 0), 0.95), match(rect(0, 0), 0.8)];

            expect(guessNumberOfItemsThreshold(matches)).toBe(2);
        });

        it('returns every match when all are above the threshold', () => {
            expect(guessNumberOfItemsThreshold([match(rect(0, 0), 1), match(rect(0, 0), 0.9)])).toBe(2);
        });

        it('honours a custom threshold', () => {
            expect(guessNumberOfItemsThreshold([match(rect(0, 0), 1), match(rect(0, 0), 0.8)], 0.75)).toBe(2);
        });
    });

    describe('convertRectToShape', () => {
        it('rounds detection matches to whole pixels without extending past the image edges', () => {
            expect(convertRectToShape(rect(1890.5, 1000.5, 29.5, 79.5), 'rectangle')).toEqual(rect(1891, 1001, 29, 79));
        });

        it('converts rectangles to a clockwise polygon', () => {
            expect(convertRectToShape(rect(1, 2, 3, 4), 'polygon')).toEqual({
                type: 'polygon',
                points: [
                    { x: 1, y: 2 },
                    { x: 4, y: 2 },
                    { x: 4, y: 6 },
                    { x: 1, y: 6 },
                ],
            });
        });
    });
});
