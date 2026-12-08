// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

const getTimeUnits = (duration: number) => {
    const hours = Math.floor(duration / (60 * 60));
    const hoursSeconds = hours * 60 * 60;

    const minutes = Math.floor((duration - hoursSeconds) / 60);
    const minutesSeconds = 60 * minutes;

    const seconds = duration - hoursSeconds - minutesSeconds;

    return { hours, minutes, seconds };
};

const paddedString = (number: number): string => Math.floor(number).toString().padStart(2, '0');

export const frameToSeconds = (frameNumber: number, fps: number): number => (fps > 0 ? frameNumber / fps : 0);

export const formatDurationText = (duration: number): string => {
    const safeDuration = Number.isFinite(duration) && duration > 0 ? duration : 0;
    const { hours, minutes, seconds } = getTimeUnits(safeDuration);

    return `${paddedString(hours)}:${paddedString(minutes)}:${paddedString(seconds)}`;
};
