// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { RunSSIMProps as ToolRunSSIMProps, SSIMMatch as ToolSSIMMatch } from '@geti-ui/smart-tools';
import { clampBox } from '@geti-ui/smart-tools/utils';
import { clamp } from 'lodash-es';

import type { Rect, RegionOfInterest, Shape } from '../../../../shared/types';
import { convertToolShapeToGetiShape, getBoundingRectFromShape, intersectionOverUnion } from '../utils';

// Upper bound on matches (template included), so a weak template can't flood the image.
export const MAX_NUMBER_ITEMS = 100;
// Scores are min-max normalised per run, so this is relative to the template's own score (1.0).
export const DEFAULT_CONFIDENCE_THRESHOLD = 0.9;
// `@geti-ui/smart-tools` resizes the SSIM search ROI to 250×250. Templates narrower than 1px after
// downscaling crash OpenCV `matchTemplate`; keep them at least 4px wide/tall by narrowing the search ROI.
const SSIM_SCALE_PX = 250;
const MIN_SSIM_TEMPLATE_PX = 4;

export type SSIMMatch = Omit<ToolSSIMMatch, 'shape'> & {
    shape: Rect;
};

export type SSIMShapeType = Extract<Shape['type'], 'rectangle' | 'polygon'>;

export type RunSSIMProps = Omit<ToolRunSSIMProps, 'roi' | 'template' | 'existingAnnotations' | 'shapeType'> & {
    roi: RegionOfInterest;
    template: Rect;
    existingAnnotations: Shape[];
};

type Dimensions = {
    width: number;
    height: number;
};

const scaleRect = (rect: Rect, from: Dimensions, to: Dimensions): Rect => {
    if (from.width === to.width && from.height === to.height) {
        return rect;
    }

    const scaleX = from.width > 0 ? to.width / from.width : 1;
    const scaleY = from.height > 0 ? to.height / from.height : 1;

    return {
        ...rect,
        x: rect.x * scaleX,
        y: rect.y * scaleY,
        width: rect.width * scaleX,
        height: rect.height * scaleY,
    };
};

const toToolRect = (rect: Rect): ToolRunSSIMProps['template'] => {
    const { x, y, width, height } = rect;

    return {
        x,
        y,
        width,
        height,
        shapeType: 'rect',
    };
};

export const getExistingRects = (shapes: Shape[]): Rect[] => {
    return shapes.map(getBoundingRectFromShape).filter((shape): shape is Rect => shape !== null);
};

// Returns a 1D search window `[offset, size]` within `[0, limit]` centered on `[start, start + length]`.
// Keeps the full axis unless the template would shrink below `MIN_SSIM_TEMPLATE_PX` on SSIM's 250×250 grid.
const getSearchWindow = (start: number, length: number, limit: number): [offset: number, size: number] => {
    const maxWindow = Math.floor((length * SSIM_SCALE_PX) / MIN_SSIM_TEMPLATE_PX);
    if (length <= 0 || maxWindow >= limit) {
        return [0, limit];
    }

    const size = Math.min(limit, Math.max(Math.ceil(length) + 1, maxWindow));
    const offset = clamp(Math.round(start + (length - size) / 2), 0, limit - size);

    return [offset, size];
};

export const toToolRunSSIMProps = ({
    imageData,
    roi,
    template,
    existingAnnotations,
    autoMergeDuplicates,
}: RunSSIMProps): ToolRunSSIMProps => {
    const scaledTemplate = scaleRect(template, roi, imageData);
    const [searchX, searchWidth] = getSearchWindow(scaledTemplate.x, scaledTemplate.width, imageData.width);
    const [searchY, searchHeight] = getSearchWindow(scaledTemplate.y, scaledTemplate.height, imageData.height);
    const searchRoi = { x: searchX, y: searchY, width: searchWidth, height: searchHeight };
    const roiTemplate: Rect = {
        ...scaledTemplate,
        x: scaledTemplate.x - searchRoi.x,
        y: scaledTemplate.y - searchRoi.y,
    };

    return {
        imageData,
        roi: searchRoi,
        template: toToolRect(roiTemplate),
        existingAnnotations: getExistingRects(existingAnnotations).map((rect) =>
            toToolRect(scaleRect(rect, roi, imageData))
        ),
        autoMergeDuplicates,
        shapeType: 'rect',
    };
};

export const convertToolMatchesToGetiMatches = (
    matches: ToolSSIMMatch[],
    from?: Dimensions,
    to?: Dimensions
): SSIMMatch[] => {
    return matches.map((match) => {
        const shape = convertToolShapeToGetiShape(match.shape);

        return {
            ...match,
            shape: from && to ? scaleRect(shape, from, to) : shape,
        };
    });
};

export const filterSSIMResults = (
    imageBounds: RegionOfInterest,
    items: SSIMMatch[],
    template: Rect,
    filter: Rect[],
    maxItems = MAX_NUMBER_ITEMS,
    overlapThreshold = 0.2
): SSIMMatch[] => {
    const collector: SSIMMatch[] = [{ shape: template, confidence: 1 }];
    const filterAsMatches = filter.map((shape) => ({ shape, confidence: 1 }));
    // smart-tools' downscaling and half-pixel offset push matches at the right/bottom edge past the image.
    const clampedItems = items.map((item) => ({
        ...item,
        shape: { type: 'rectangle' as const, ...clampBox(item.shape, imageBounds) },
    }));

    for (const value of clampedItems) {
        if (collector.length >= maxItems) {
            break;
        }

        const overlapsWithExisting = [...filterAsMatches, ...collector].some(
            (otherMatch) => intersectionOverUnion(otherMatch.shape, value.shape) > overlapThreshold
        );

        if (!overlapsWithExisting) {
            collector.push(value);
        }
    }

    return collector;
};

export const guessNumberOfItemsThreshold = (
    matches: SSIMMatch[],
    confidenceThreshold = DEFAULT_CONFIDENCE_THRESHOLD
): number => {
    const guess = matches.findIndex(({ confidence }) => confidence < confidenceThreshold);

    return guess === -1 ? matches.length : guess;
};

export const convertRectToShape = (rectangle: Rect, shapeType: SSIMShapeType): Shape => {
    if (shapeType === 'rectangle') {
        const left = Math.round(rectangle.x);
        const top = Math.round(rectangle.y);

        return {
            type: shapeType,
            x: left,
            y: top,
            width: Math.round(rectangle.x + rectangle.width) - left,
            height: Math.round(rectangle.y + rectangle.height) - top,
        };
    }

    return {
        type: 'polygon',
        points: [
            { x: rectangle.x, y: rectangle.y },
            { x: rectangle.x + rectangle.width, y: rectangle.y },
            { x: rectangle.x + rectangle.width, y: rectangle.y + rectangle.height },
            { x: rectangle.x, y: rectangle.y + rectangle.height },
        ],
    };
};
