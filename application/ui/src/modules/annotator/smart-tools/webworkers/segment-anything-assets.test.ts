// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

const ortEnv: { wasm: { wasmBinary?: ArrayBufferLike | Uint8Array } } = { wasm: { wasmBinary: undefined } };

rs.mock('@geti-ui/smart-tools/utils', () => ({ setOpenCVSourceUrl: rs.fn() }));
rs.mock('@geti-ui/smart-tools/segment-anything', () => ({
    SegmentAnythingModels: { decoder: '/static/assets/decoder.onnx' },
}));
rs.mock('onnxruntime-web', () => ({ env: ortEnv }));

const STALL_TIMEOUT_MS = 30_000;

const toAbsoluteUrl = (url: string) => new URL(url, self.location.href).href;

const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Sends `chunks` one-byte chunks, each `intervalMs` after the previous one. Like a real fetch,
// the body errors once the request is aborted.
const slowResponse = (signal: AbortSignal, chunks: number, intervalMs: number) => {
    let sent = 0;

    return new Response(
        new ReadableStream<Uint8Array>({
            start: (controller) => signal.addEventListener('abort', () => controller.error(signal.reason)),
            pull: async (controller) => {
                await delay(intervalMs);

                if (sent++ < chunks) {
                    controller.enqueue(new Uint8Array(1));
                } else {
                    controller.close();
                }
            },
        })
    );
};

const mockNetwork = (respond: (url: string, signal?: AbortSignal) => Response) => {
    const networkFetch = rs.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = input instanceof Request ? input.url : input.toString();

        return respond(url, init?.signal ?? undefined);
    });

    rs.stubGlobal('fetch', networkFetch);

    return networkFetch;
};

const loadModule = async () => {
    rs.resetModules();

    const [{ OPENCV_SOURCE_PATH }, assets] = await Promise.all([
        import('./opencv-source'),
        import('./segment-anything-assets'),
    ]);

    return {
        ...assets,
        opencvUrl: toAbsoluteUrl(OPENCV_SOURCE_PATH),
        ortWasmUrl: toAbsoluteUrl(assets.ORT_WASM_PATHS.wasm),
        ortMjsUrl: toAbsoluteUrl(assets.ORT_WASM_PATHS.mjs),
        decoderUrl: toAbsoluteUrl('/static/assets/decoder.onnx'),
    };
};

describe('prefetchSegmentAnythingAssets', () => {
    afterEach(() => {
        ortEnv.wasm.wasmBinary = undefined;
        rs.useRealTimers();
        rs.unstubAllGlobals();
    });

    it('fingerprints copied OpenCV and ORT runtime assets', async () => {
        mockNetwork(() => new Response('ok'));
        const { opencvUrl, ortWasmUrl, ortMjsUrl } = await loadModule();

        expect(opencvUrl).toMatch(/\/opencv\/opencv\.[0-9a-f]{10}\.js$/);
        expect(ortWasmUrl).toMatch(/\/ort\/ort-wasm-simd-threaded\.jsep\.[0-9a-f]{10}\.wasm$/);
        expect(ortMjsUrl).toMatch(/\/ort\/ort-wasm-simd-threaded\.jsep\.[0-9a-f]{10}\.mjs$/);
    });

    it('downloads every asset and hands bytes to OpenCV, ORT, and the decoder until released', async () => {
        const networkFetch = mockNetwork((url) => new Response(`payload:${url}`));
        const { prefetchSegmentAnythingAssets, releaseSegmentAnythingAssets, opencvUrl, ortWasmUrl, decoderUrl } =
            await loadModule();

        await prefetchSegmentAnythingAssets(STALL_TIMEOUT_MS);

        expect(networkFetch.mock.calls.map(([url]) => url)).toEqual([opencvUrl, ortWasmUrl, decoderUrl]);
        expect(new TextDecoder().decode(ortEnv.wasm.wasmBinary as ArrayBuffer)).toBe(`payload:${ortWasmUrl}`);

        networkFetch.mockClear();

        // Subsequent smart-tools fetches for OpenCV and the decoder are served from memory without hitting the network.
        expect(await (await self.fetch(opencvUrl)).text()).toBe(`payload:${opencvUrl}`);
        expect(await (await self.fetch(decoderUrl)).text()).toBe(`payload:${decoderUrl}`);
        expect(networkFetch).not.toHaveBeenCalled();

        // Non-prefetched URLs pass straight through to the network.
        await self.fetch('/other/asset');
        expect(networkFetch).toHaveBeenCalledTimes(1);

        // Once released, buffers are freed and subsequent fetches go back to the network.
        releaseSegmentAnythingAssets();
        expect(ortEnv.wasm.wasmBinary).toBeUndefined();

        networkFetch.mockClear();
        await self.fetch(decoderUrl);
        expect(networkFetch).toHaveBeenCalledTimes(1);
    });

    it('keeps a slow download going as long as data keeps arriving', async () => {
        rs.useFakeTimers();
        let ortWasmUrl = '';
        mockNetwork((url, signal) =>
            url === ortWasmUrl && signal ? slowResponse(signal, 3, STALL_TIMEOUT_MS - 1) : new Response('ok')
        );

        const loaded = await loadModule();
        ortWasmUrl = loaded.ortWasmUrl;
        const prefetch = loaded.prefetchSegmentAnythingAssets(STALL_TIMEOUT_MS);

        await rs.advanceTimersByTimeAsync(4 * (STALL_TIMEOUT_MS - 1));

        await expect(prefetch).resolves.toBeUndefined();
    });

    it('fails a download once no data arrives for the stall timeout', async () => {
        rs.useFakeTimers();
        let ortWasmUrl = '';
        mockNetwork((url, signal) =>
            url === ortWasmUrl && signal ? slowResponse(signal, 1, STALL_TIMEOUT_MS + 1) : new Response('ok')
        );

        const loaded = await loadModule();
        ortWasmUrl = loaded.ortWasmUrl;
        const rejection = expect(loaded.prefetchSegmentAnythingAssets(STALL_TIMEOUT_MS)).rejects.toThrow(
            `No data received for 30s while downloading ${ortWasmUrl}`
        );

        await rs.advanceTimersByTimeAsync(STALL_TIMEOUT_MS);
        await rejection;
    });

    it('fails when the server does not return the asset', async () => {
        let decoderUrl = '';
        mockNetwork((url) => (url === decoderUrl ? new Response(null, { status: 404 }) : new Response('ok')));

        const loaded = await loadModule();
        decoderUrl = loaded.decoderUrl;

        await expect(loaded.prefetchSegmentAnythingAssets(STALL_TIMEOUT_MS)).rejects.toThrow(
            `Failed to download ${decoderUrl} (404)`
        );
    });
});
