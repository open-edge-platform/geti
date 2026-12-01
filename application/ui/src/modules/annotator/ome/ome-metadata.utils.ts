// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { OmeChannelSetting, OmeImageMetadata } from '@/api/types';

const DEFAULT_CHANNEL_COLORS = ['#FF0000', '#00FF00', '#0000FF'] as const;

export interface ParsedOmeIntensityWindow {
    min: number;
    max: number;
    start: number;
    end: number;
}

export interface ParsedOmeChannelInfo {
    index: number;
    name?: string;
    color?: string;
    emissionWavelength?: number;
    window?: ParsedOmeIntensityWindow;
}

export interface ParsedOmePyramidLevel {
    level: number;
    width: number;
    height: number;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
    typeof value === 'object' && value !== null && !Array.isArray(value);

const isFiniteNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);

const parseWindow = (value: unknown): ParsedOmeIntensityWindow | undefined => {
    if (!isRecord(value)) {
        return undefined;
    }

    const { min, max, start, end } = value;

    if (!isFiniteNumber(min) || !isFiniteNumber(max) || !isFiniteNumber(start) || !isFiniteNumber(end) || min >= max) {
        return undefined;
    }

    return { min, max, start, end };
};

export const parseOmeChannels = (metadata: OmeImageMetadata): ParsedOmeChannelInfo[] => {
    const rawChannels = metadata.channels ?? [];
    const channels: ParsedOmeChannelInfo[] = [];

    for (const rawChannel of rawChannels) {
        if (!isRecord(rawChannel) || !isFiniteNumber(rawChannel.index)) {
            continue;
        }

        channels.push({
            index: rawChannel.index,
            name: typeof rawChannel.name === 'string' && rawChannel.name.trim() !== '' ? rawChannel.name : undefined,
            color: typeof rawChannel.color === 'string' ? rawChannel.color : undefined,
            emissionWavelength: isFiniteNumber(rawChannel.emission_wavelength)
                ? rawChannel.emission_wavelength
                : undefined,
            window: parseWindow(rawChannel.window),
        });
    }

    return channels.sort((left, right) => left.index - right.index);
};

export const parseOmePyramidLevels = (metadata: OmeImageMetadata): ParsedOmePyramidLevel[] => {
    const rawLevels = metadata.pyramid_levels ?? [];
    const levels: ParsedOmePyramidLevel[] = [];

    for (const rawLevel of rawLevels) {
        if (
            !isRecord(rawLevel) ||
            !isFiniteNumber(rawLevel.level) ||
            !isFiniteNumber(rawLevel.width) ||
            !isFiniteNumber(rawLevel.height) ||
            rawLevel.width <= 0 ||
            rawLevel.height <= 0
        ) {
            continue;
        }

        levels.push({
            level: rawLevel.level,
            width: rawLevel.width,
            height: rawLevel.height,
        });
    }

    return levels.sort((left, right) => left.level - right.level);
};

export const isFloatOmePixelType = (pixelType: string): boolean => {
    const normalized = pixelType.toLowerCase();

    return normalized === 'float' || normalized === 'double';
};

export const getOmeSliderStep = (min: number, max: number, isFloat: boolean): number => {
    const span = max - min;

    if (!Number.isFinite(span) || span <= 0) {
        return 1;
    }

    if (!isFloat) {
        return 1;
    }

    const rawStep = span / 200;

    return 10 ** Math.floor(Math.log10(rawStep));
};

// Backend `PUT /channel-view` treats unlisted channels as hidden, so saved views may omit channels.
// Expand them back to `0..size_c - 1` so hidden channels remain toggleable in the UI.
export const normalizeOmeChannelSettings = (
    metadata: OmeImageMetadata,
    parsedChannels: ParsedOmeChannelInfo[],
    settings: OmeChannelSetting[]
): OmeChannelSetting[] => {
    const byIndex = new Map(settings.map((setting) => [setting.channel, setting]));
    const infoByIndex = new Map(parsedChannels.map((info) => [info.index, info]));
    const isFloat = isFloatOmePixelType(metadata.pixel_type);

    return Array.from({ length: metadata.size_c }, (_, index) => {
        const existing = byIndex.get(index);
        if (existing !== undefined) {
            return existing;
        }

        const info = infoByIndex.get(index);
        const defaultColor = info?.color ?? (metadata.size_c === 1 ? '#FFFFFF' : DEFAULT_CHANNEL_COLORS[index % 3]);

        return {
            channel: index,
            color: defaultColor.toUpperCase(),
            enabled: false,
            window_min: info?.window?.start ?? 0,
            window_max: info?.window?.end ?? (isFloat ? 1 : 65535),
        };
    });
};
