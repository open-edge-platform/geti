// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

export const createWorkerErrorMonitor = (worker: Worker, workerLabel: string) => {
    let rejectOnError: (error: Error) => void = () => undefined;
    const onWorkerError = new Promise<never>((_, reject) => {
        rejectOnError = reject;
    });
    // Avoid unhandled rejections if an error event arrives when no promise is racing it.
    onWorkerError.catch(() => undefined);

    const handleError = (event: ErrorEvent) => {
        rejectOnError(new Error(event.message || `${workerLabel} worker failed to start`));
    };
    const handleMessageError = () => {
        rejectOnError(new Error(`${workerLabel} worker failed to deserialize a message`));
    };

    worker.addEventListener('error', handleError);
    worker.addEventListener('messageerror', handleMessageError);

    return {
        race: <T>(promise: Promise<T>) => Promise.race([promise, onWorkerError]),
        cleanup: () => {
            worker.removeEventListener('error', handleError);
            worker.removeEventListener('messageerror', handleMessageError);
        },
    };
};
