// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
    getMockedMediaImage,
    getMockedOmeImage,
    getMockedOmePlane,
    getMockedVideo,
    getMockedVideoFrame,
} from 'mocks/mock-media';

import {
    getMediaItemBinaryUrl,
    getMediaItemKey,
    getMediaItemPredictionPlaneRange,
    getMediaItemPredictionRange,
    getMediaItemQueryParams,
    isAnnotatableMedia,
    isOme,
} from './media-item-utils';
import { getMediaBinaryUrl, getOmeRenderUrl } from './media-url.utils';

const image = getMockedMediaImage({ id: 'image-1' });
const video = getMockedVideo({ id: 'video-1' });
const videoFrame = getMockedVideoFrame({ id: 'video-1', frame_number: 7, frame_stride: 30 });
const omeImage = getMockedOmeImage({ id: 'ome-1' });
const omePlane = getMockedOmePlane({ id: 'ome-1', z_index: 4, t_index: 2 });

describe('media-item utils', () => {
    it.each([
        { name: 'image', media: image, expected: true },
        { name: 'video frame', media: videoFrame, expected: true },
        { name: 'OME plane', media: omePlane, expected: true },
        { name: 'video', media: video, expected: false },
        { name: 'OME image', media: omeImage, expected: false },
        { name: 'undefined', media: undefined, expected: false },
    ])('isAnnotatableMedia is $expected for $name', ({ media, expected }) => {
        expect(isAnnotatableMedia(media)).toBe(expected);
    });

    it.each([
        { name: 'OME image', media: omeImage, expected: true },
        { name: 'OME plane', media: omePlane, expected: true },
        { name: 'image', media: image, expected: false },
        { name: 'video', media: video, expected: false },
        { name: 'video frame', media: videoFrame, expected: false },
        { name: 'undefined', media: undefined, expected: false },
    ])('isOme is $expected for $name', ({ media, expected }) => {
        expect(isOme(media)).toBe(expected);
    });
    describe.each([
        { name: 'image', media: image },
        { name: 'video', media: video },
    ])('for a media item addressed by id only ($name)', ({ media }) => {
        it('builds every address from the id', () => {
            expect(getMediaItemKey(media)).toBe(media.id);
            expect(getMediaItemQueryParams(media)).toBeUndefined();
            expect(getMediaItemBinaryUrl('p1', media)).toBe(getMediaBinaryUrl('p1', media.id));
            expect(getMediaItemPredictionRange(media)).toBeNull();
            expect(getMediaItemPredictionPlaneRange(media)).toBeNull();
        });
    });

    describe('for a video frame', () => {
        it('addresses the item by its id and frame number', () => {
            expect(getMediaItemKey(videoFrame)).toBe('video-1-7');
            expect(getMediaItemQueryParams(videoFrame)).toEqual({ frame_index: 7 });
            expect(getMediaItemBinaryUrl('p1', videoFrame)).toBe(`${getMediaBinaryUrl('p1', 'video-1')}?frame_index=7`);
            expect(getMediaItemPredictionRange(videoFrame)).toEqual({ start_frame: 7, end_frame: 7, stride: 30 });
            expect(getMediaItemPredictionPlaneRange(videoFrame)).toBeNull();
        });
    });

    describe('for an OME image and plane', () => {
        it('addresses an OME plane by id and (z, t) with a single-plane prediction range and render URL', () => {
            expect(getMediaItemKey(omePlane)).toBe('ome-1-z4-t2');
            expect(getMediaItemQueryParams(omePlane)).toEqual({ z: 4, t: 2 });
            expect(getMediaItemBinaryUrl('p1', omePlane)).toBe(
                getOmeRenderUrl('p1', { id: 'ome-1', z_index: 4, t_index: 2 })
            );
            expect(getMediaItemPredictionRange(omePlane)).toBeNull();
            expect(getMediaItemPredictionPlaneRange(omePlane)).toEqual({
                z: { start: 4, end: 4, stride: 1 },
                t: { start: 2, end: 2, stride: 1 },
            });
        });

        it('predicts plane (0, 0) and uses render URL for an OME image container', () => {
            expect(getMediaItemKey(omeImage)).toBe('ome-1');
            expect(getMediaItemQueryParams(omeImage)).toBeUndefined();
            expect(getMediaItemBinaryUrl('p1', omeImage)).toBe(
                getOmeRenderUrl('p1', { id: 'ome-1', z_index: 0, t_index: 0 })
            );
            expect(getMediaItemPredictionRange(omeImage)).toBeNull();
            expect(getMediaItemPredictionPlaneRange(omeImage)).toEqual({
                z: { start: 0, end: 0, stride: 1 },
                t: { start: 0, end: 0, stride: 1 },
            });
        });
    });
});
