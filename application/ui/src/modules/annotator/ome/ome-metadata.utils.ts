// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { OmeChannelSetting, OmeImageMetadata, OmeIntensityWindow } from '@/api/types';

// Mirrors backend `_DEFAULT_COLORS` in `app/services/ome/rendering.py`:
// 12 saturated hues in 120°-spaced triads for additive compositing, keeping channels 0-2 as R/G/B.
export const DEFAULT_CHANNEL_COLORS = [
    '#FF0000',
    '#00FF00',
    '#0000FF',
    '#00FFFF',
    '#FF00FF',
    '#FFFF00',
    '#FF8000',
    '#00FF80',
    '#8000FF',
    '#0080FF',
    '#FF0080',
    '#80FF00',
] as const;

export type OmeIntensityRange = {
    min: number;
    max: number;
};

const OME_PIXEL_TYPE_RANGES: Record<string, OmeIntensityRange> = {
    bit: { min: 0, max: 1 },
    uint8: { min: 0, max: 255 },
    uint16: { min: 0, max: 65535 },
    uint32: { min: 0, max: 4294967295 },
    int8: { min: -128, max: 127 },
    int16: { min: -32768, max: 32767 },
    int32: { min: -2147483648, max: 2147483647 },
    float: { min: 0, max: 1 },
    double: { min: 0, max: 1 },
};

const FALLBACK_INTENSITY_RANGE: OmeIntensityRange = { min: 0, max: 65535 };

export const isFloatOmePixelType = (pixelType: string): boolean => {
    const normalized = pixelType.toLowerCase();

    return normalized === 'float' || normalized === 'double';
};

export const getDefaultOmeIntensityRange = (pixelType: string): OmeIntensityRange =>
    OME_PIXEL_TYPE_RANGES[pixelType.toLowerCase()] ?? FALLBACK_INTENSITY_RANGE;

export const getOmeSliderStep = (min: number, max: number, isFloat: boolean): number => {
    const span = max - min;

    if (!isFloat || !Number.isFinite(span) || span <= 0) {
        return 1;
    }

    const FLOAT_SLIDER_MIN_STEPS = 200;

    return 10 ** Math.floor(Math.log10(span / FLOAT_SLIDER_MIN_STEPS));
};

const toValidIntensityRange = (
    min: number | null | undefined,
    max: number | null | undefined,
    fallback: OmeIntensityRange
): OmeIntensityRange => (min != null && max != null && min < max ? { min, max } : fallback);

export const getOmeChannelSliderBounds = (
    pixelType: string,
    window: OmeIntensityWindow | null | undefined,
    setting: Pick<OmeChannelSetting, 'window_min' | 'window_max'>
): { minValue: number; maxValue: number; step: number } => {
    const base = toValidIntensityRange(window?.min, window?.max, getDefaultOmeIntensityRange(pixelType));
    const minValue = Math.min(base.min, setting.window_min);
    const maxValue = Math.max(base.max, setting.window_max);
    const step = getOmeSliderStep(minValue, maxValue, isFloatOmePixelType(pixelType));

    return { minValue, maxValue, step };
};

// Backend `PUT /channel-view` treats unlisted channels as hidden, so saved views may omit channels.
// Expand them back to `0..size_c - 1` so hidden channels remain toggleable in the UI.
export const normalizeOmeChannelSettings = (
    metadata: OmeImageMetadata,
    settings: OmeChannelSetting[]
): OmeChannelSetting[] => {
    const byIndex = new Map(settings.map((setting) => [setting.channel, setting]));
    const infoByIndex = new Map((metadata.channels ?? []).map((info) => [info.index, info]));
    const defaultRange = getDefaultOmeIntensityRange(metadata.pixel_type);

    return Array.from({ length: metadata.size_c }, (_, index) => {
        const existing = byIndex.get(index);
        if (existing !== undefined) {
            return existing;
        }

        const info = infoByIndex.get(index);
        const defaultColor =
            info?.color ??
            (metadata.size_c === 1 ? '#FFFFFF' : DEFAULT_CHANNEL_COLORS[index % DEFAULT_CHANNEL_COLORS.length]);
        const initialWindow = toValidIntensityRange(info?.window?.start, info?.window?.end, defaultRange);

        return {
            channel: index,
            color: defaultColor.toUpperCase(),
            enabled: false,
            window_min: initialWindow.min,
            window_max: initialWindow.max,
        };
    });
};
