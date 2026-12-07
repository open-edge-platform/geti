// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { MediaVideoFrame } from '@/api/types';

import { formatDurationText } from './time-utils';

type VideoDurationProps = {
    videoFrame: MediaVideoFrame;
};

export const VideoDuration = ({ videoFrame }: VideoDurationProps) => {
    const currentTime = videoFrame.fps > 0 ? videoFrame.frame_number / videoFrame.fps : 0;
    const endTime = videoFrame.duration;

    const currentFormattedTime = formatDurationText(currentTime);
    const endFormattedTime = formatDurationText(endTime);

    return (
        <span aria-label={'Video duration'}>
            {currentFormattedTime} / {endFormattedTime}
        </span>
    );
};
