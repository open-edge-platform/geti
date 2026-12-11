// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { acceptedExtensions, acceptedVideoExtensions, isOmeFile, isVideoFile } from './media-file-utils';

const getFile = (name: string) => new File([''], name);

describe('media-file-utils', () => {
    describe('acceptedExtensions', () => {
        it.each(['.jpg', '.png', '.tif', '.tiff', '.mp4', '.zip'])('accepts %s uploads', (extension) => {
            expect(acceptedExtensions.split(',')).toContain(extension);
        });
    });

    describe('acceptedVideoExtensions', () => {
        it('only lists video formats', () => {
            expect(acceptedVideoExtensions).toBe('.mp4,.avi,.mkv,.mov,.webm,.m4v');
        });
    });

    describe('isVideoFile', () => {
        it.each(['clip.mp4', 'clip.MOV', 'my.clip.webm'])('is true for %s', (name) => {
            expect(isVideoFile(getFile(name))).toBe(true);
        });

        it.each(['photo.png', 'scan.ome.tiff', 'archive.ome.zip', 'archive.zip'])('is false for %s', (name) => {
            expect(isVideoFile(getFile(name))).toBe(false);
        });
    });

    describe('isOmeFile', () => {
        it.each([
            'sample.ome.tif',
            'sample.ome.tiff',
            'sample.ome.zip',
            'sample.zarr.zip',
            'sample.zip',
            'SAMPLE.OME.TIFF',
            'Sample.Ome.Zip',
            'ome.zip',
        ])('is true for %s', (name) => {
            expect(isOmeFile(getFile(name))).toBe(true);
        });

        it.each(['sample.tif', 'sample.tiff', 'sample.png', 'sample.ome', 'sample.ome.png', '.zip'])(
            'is false for %s',
            (name) => {
                expect(isOmeFile(getFile(name))).toBe(false);
            }
        );
    });
});
