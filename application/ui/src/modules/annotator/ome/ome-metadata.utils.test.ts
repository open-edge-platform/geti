// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { getMockedOmeImageMetadata } from 'mocks/mock-ome';

import {
    DEFAULT_CHANNEL_COLORS,
    getDefaultOmeIntensityRange,
    getOmeSliderStep,
    isFloatOmePixelType,
    normalizeOmeChannelSettings,
} from './ome-metadata.utils';

describe('ome-metadata.utils', () => {
    it('identifies floating-point pixel types and computes appropriate slider steps', () => {
        expect(isFloatOmePixelType('float')).toBe(true);
        expect(isFloatOmePixelType('double')).toBe(true);
        expect(isFloatOmePixelType('uint16')).toBe(false);

        expect(getOmeSliderStep(0, 65535, false)).toBe(1);
        expect(getOmeSliderStep(0, 1, true)).toBe(0.001);
        expect(getOmeSliderStep(0, 100, true)).toBe(0.1);
    });

    it('expands omitted hidden channels back to 0..size_c - 1', () => {
        const metadata = getMockedOmeImageMetadata({
            size_c: 3,
            channels: [
                { index: 0, name: 'DAPI', color: '#0000ff', window: { min: 0, max: 4095, start: 0, end: 4095 } },
                { index: 1, name: 'GFP', color: '#00ff00', window: { min: 0, max: 4095, start: 10, end: 2000 } },
            ],
        });
        const normalized = normalizeOmeChannelSettings(metadata, [
            { channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2500 },
        ]);

        expect(normalized).toEqual([
            { channel: 0, color: '#3B6CFF', enabled: true, window_min: 100, window_max: 2500 },
            { channel: 1, color: '#00FF00', enabled: false, window_min: 10, window_max: 2000 },
            { channel: 2, color: '#0000FF', enabled: false, window_min: 0, window_max: 65535 },
        ]);
    });

    it.each([
        ['bit', { min: 0, max: 1 }],
        ['uint8', { min: 0, max: 255 }],
        ['uint16', { min: 0, max: 65535 }],
        ['uint32', { min: 0, max: 4294967295 }],
        ['int8', { min: -128, max: 127 }],
        ['int16', { min: -32768, max: 32767 }],
        ['int32', { min: -2147483648, max: 2147483647 }],
        ['float', { min: 0, max: 1 }],
        ['double', { min: 0, max: 1 }],
        ['unknown', { min: 0, max: 65535 }],
    ])('derives fallback intensity range for %s pixel type', (pixelType, expected) => {
        expect(getDefaultOmeIntensityRange(pixelType)).toEqual(expected);
    });

    it('uses pixel_type bounds when normalizing channels without window metadata', () => {
        const uint8Metadata = getMockedOmeImageMetadata({ size_c: 1, pixel_type: 'uint8', channels: [] });
        const int16Metadata = getMockedOmeImageMetadata({ size_c: 1, pixel_type: 'int16', channels: [] });

        expect(normalizeOmeChannelSettings(uint8Metadata, [])).toEqual([
            { channel: 0, color: '#FFFFFF', enabled: false, window_min: 0, window_max: 255 },
        ]);
        expect(normalizeOmeChannelSettings(int16Metadata, [])).toEqual([
            { channel: 0, color: '#FFFFFF', enabled: false, window_min: -32768, window_max: 32767 },
        ]);
    });

    it('assigns deterministic distinct default colors for multi-channel images before cycling', () => {
        const metadata = getMockedOmeImageMetadata({
            size_c: DEFAULT_CHANNEL_COLORS.length + 3,
            channels: [],
        });

        const first = normalizeOmeChannelSettings(metadata, []);
        const second = normalizeOmeChannelSettings(metadata, []);
        const colors = first.map(({ color }) => color);

        expect(colors).toEqual(second.map(({ color }) => color));
        expect(colors.slice(0, 3)).toEqual(['#FF0000', '#00FF00', '#0000FF']);
        expect(new Set(colors.slice(0, DEFAULT_CHANNEL_COLORS.length)).size).toBe(DEFAULT_CHANNEL_COLORS.length);
        expect(colors).not.toContain('#FFFFFF');
        expect(colors.slice(DEFAULT_CHANNEL_COLORS.length)).toEqual(colors.slice(0, 3));
    });
});
