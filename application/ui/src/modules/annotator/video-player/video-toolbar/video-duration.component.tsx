// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { MediaVideoFrame } from '@/api/types';

import { formatDurationText, frameToSeconds } from './time-utils';

type VideoDurationProps = {
    videoFrame: MediaVideoFrame;
};

export const VideoDuration = ({ videoFrame }: VideoDurationProps) => {
    const currentTime = frameToSeconds(videoFrame.frame_number, videoFrame.fps);
    const endTime = videoFrame.duration;

    const currentFormattedTime = formatDurationText(currentTime);
    const endFormattedTime = formatDurationText(endTime);

    return (
        <span aria-label={'Video duration'}>
            {currentFormattedTime} / {endFormattedTime}
        </span>
    );
};
