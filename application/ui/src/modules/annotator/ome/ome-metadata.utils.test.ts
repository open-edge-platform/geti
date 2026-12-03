// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { OmeImageMetadata } from '@/api/types';
import { getMockedOmeImageMetadata } from 'mocks/mock-ome';

import {
    getDefaultOmeIntensityRange,
    getOmeSliderStep,
    isFloatOmePixelType,
    normalizeOmeChannelSettings,
    parseOmeChannels,
    parseOmePyramidLevels,
} from './ome-metadata.utils';

describe('ome-metadata.utils', () => {
    it('parses and sorts valid channel metadata while skipping malformed entries', () => {
        const metadata = getMockedOmeImageMetadata({
            channels: [
                {
                    index: 2,
                    name: 'Cy5',
                    color: '#ff0000',
                    emission_wavelength: 670,
                    window: { min: 0, max: 4095, start: 100, end: 3000 },
                },
                { invalid: true } as unknown as NonNullable<OmeImageMetadata['channels']>[number],
                { index: 0, name: 'DAPI', window: { min: 0, max: 0, start: 0, end: 0 } },
            ],
        });

        expect(parseOmeChannels(metadata)).toEqual([
            { index: 0, name: 'DAPI', color: undefined, emissionWavelength: undefined, window: undefined },
            {
                index: 2,
                name: 'Cy5',
                color: '#ff0000',
                emissionWavelength: 670,
                window: { min: 0, max: 4095, start: 100, end: 3000 },
            },
        ]);
    });

    it('parses and sorts pyramid levels while ignoring invalid dimensions', () => {
        const metadata = getMockedOmeImageMetadata({
            pyramid_levels: [
                { level: 2, width: 1000, height: 750 },
                { level: 0, width: 4000, height: 3000 },
                { level: 1, width: 0, height: 1500 },
            ],
        });

        expect(parseOmePyramidLevels(metadata)).toEqual([
            { level: 0, width: 4000, height: 3000 },
            { level: 2, width: 1000, height: 750 },
        ]);
    });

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
        const parsedChannels = parseOmeChannels(metadata);
        const normalized = normalizeOmeChannelSettings(metadata, parsedChannels, [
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

        expect(normalizeOmeChannelSettings(uint8Metadata, [], [])).toEqual([
            { channel: 0, color: '#FFFFFF', enabled: false, window_min: 0, window_max: 255 },
        ]);
        expect(normalizeOmeChannelSettings(int16Metadata, [], [])).toEqual([
            { channel: 0, color: '#FFFFFF', enabled: false, window_min: -32768, window_max: 32767 },
        ]);
    });
});
