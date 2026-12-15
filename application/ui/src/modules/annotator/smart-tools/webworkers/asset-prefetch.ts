// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

export const toAbsoluteUrl = (url: string | URL): string => new URL(url, self.location.href).href;

const prefetchedAssets = new Map<string, ArrayBuffer>();
const networkFetch = self.fetch.bind(self);

// smart-tools fetches OpenCV and ONNX models via `self.fetch`. Serving prefetched bytes from
// memory during worker boot avoids a second network download when the HTTP cache cannot store them
// (e.g. Chromium on a self-signed HTTPS origin, or WebKit for large binaries).
self.fetch = (input, init) => {
    const url = input instanceof Request ? input.url : toAbsoluteUrl(input);
    const asset = prefetchedAssets.get(url);

    return asset === undefined ? networkFetch(input, init) : Promise.resolve(new Response(asset));
};

export const setPrefetchedAsset = (url: string, buffer: ArrayBuffer): void => {
    prefetchedAssets.set(url, buffer);
};

export const clearPrefetchedAssets = (): void => {
    prefetchedAssets.clear();
};

export const downloadWithStallTimeout = async (url: string, stallTimeoutMs: number): Promise<ArrayBuffer> => {
    const controller = new AbortController();
    let stallTimer: ReturnType<typeof setTimeout> | undefined;

    const restartStallTimer = () => {
        clearTimeout(stallTimer);
        stallTimer = setTimeout(() => {
            controller.abort(new Error(`No data received for ${stallTimeoutMs / 1000}s while downloading ${url}`));
        }, stallTimeoutMs);
    };

    try {
        restartStallTimer();

        const response = await networkFetch(url, { signal: controller.signal });

        if (!response.ok || response.body === null) {
            throw new Error(`Failed to download ${url} (${response.status})`);
        }

        const restartStallTimerOnEveryChunk = new TransformStream<Uint8Array, Uint8Array>({
            transform: (chunk, stream) => {
                restartStallTimer();
                stream.enqueue(chunk);
            },
        });

        return await new Response(response.body.pipeThrough(restartStallTimerOnEveryChunk)).arrayBuffer();
    } catch (error) {
        throw controller.signal.aborted ? controller.signal.reason : error;
    } finally {
        clearTimeout(stallTimer);
    }
};
