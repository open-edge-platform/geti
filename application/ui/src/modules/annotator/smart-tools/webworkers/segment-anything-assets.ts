// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { SegmentAnythingModels } from '@geti-ui/smart-tools/segment-anything';
import { env } from 'onnxruntime-web';

import { clearPrefetchedAssets, downloadWithStallTimeout, setPrefetchedAsset, toAbsoluteUrl } from './asset-prefetch';
import { OPENCV_SOURCE_PATH } from './opencv-source';

export const ORT_WASM_PATHS = {
    wasm: `${process.env.ASSET_PREFIX}/ort/${process.env.ORT_WASM_FILENAME}`,
    mjs: `${process.env.ASSET_PREFIX}/ort/${process.env.ORT_MJS_FILENAME}`,
};

const OPENCV_URL = toAbsoluteUrl(OPENCV_SOURCE_PATH);
const ORT_WASM_URL = toAbsoluteUrl(ORT_WASM_PATHS.wasm);
const DECODER_URL = toAbsoluteUrl(SegmentAnythingModels.decoder);

// Downloads the large runtime assets ahead of build/init so those timeouts measure compilation
// rather than a slow first download. A download only fails once no data has arrived for
// `stallTimeoutMs`. Call `releaseSegmentAnythingAssets` once decoder init completes to free the
// raw buffers.
export const prefetchSegmentAnythingAssets = async (stallTimeoutMs: number): Promise<void> => {
    const [opencv, ortWasm, decoder] = await Promise.all(
        [OPENCV_URL, ORT_WASM_URL, DECODER_URL].map((url) => downloadWithStallTimeout(url, stallTimeoutMs))
    );

    setPrefetchedAsset(OPENCV_URL, opencv);
    setPrefetchedAsset(DECODER_URL, decoder);
    env.wasm.wasmBinary = ortWasm;
};

export const releaseSegmentAnythingAssets = (): void => {
    clearPrefetchedAssets();
    env.wasm.wasmBinary = undefined;
};
