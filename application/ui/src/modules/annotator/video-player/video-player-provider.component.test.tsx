// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import type { MediaVideoFrame } from '@/api/types';
import { act, fireEvent, screen } from '@testing-library/react';
import { getMockedVideoFrame } from 'mocks/mock-media';
import { render } from 'test-utils/render';

import { useVideoPlayerContext, VideoPlayerProvider } from './video-player-provider.component';

type ContextHolder = { current: ReturnType<typeof useVideoPlayerContext> };

const VideoPlayerProbe = ({ contextRef }: { contextRef: ContextHolder }) => {
    const context = useVideoPlayerContext();
    contextRef.current = context;

    return (
        <div>
            <span data-testid='video-id'>{context?.videoFrame.id ?? 'none'}</span>
            <span data-testid='frame-number'>{context?.videoFrame.frame_number ?? 'none'}</span>
            <span data-testid='step'>{context?.step ?? 'none'}</span>
            <span data-testid='playback-rate'>{context?.playbackRate ?? 'none'}</span>
            <span data-testid='is-playing'>{String(context?.videoControls.isPlaying ?? false)}</span>
        </div>
    );
};

const renderVideoPlayer = (initialFrame: MediaVideoFrame | undefined) => {
    const contextRef: ContextHolder = { current: null };
    let updateFrame: (frame: MediaVideoFrame | undefined) => void = () => undefined;

    const Harness = () => {
        const [videoFrame, setVideoFrame] = useState<MediaVideoFrame | undefined>(initialFrame);
        updateFrame = setVideoFrame;

        return (
            <VideoPlayerProvider videoFrame={videoFrame} changeSelectedMediaItem={rs.fn()}>
                <VideoPlayerProbe contextRef={contextRef} />
            </VideoPlayerProvider>
        );
    };

    const result = render(<Harness />);

    return {
        ...result,
        contextRef,
        setVideoFrame: (frame: MediaVideoFrame | undefined) => {
            act(() => {
                updateFrame(frame);
            });
        },
    };
};

describe('VideoPlayerProvider', () => {
    it('initializes step from frame_stride when switching from a non-video item to a video', () => {
        const video = getMockedVideoFrame({ id: 'video-1', frame_number: 12, frame_stride: 30, fps: 30 });
        const { contextRef, setVideoFrame } = renderVideoPlayer(undefined);

        expect(screen.getByTestId('video-id')).toHaveTextContent('none');

        setVideoFrame(video);

        expect(screen.getByTestId('video-id')).toHaveTextContent('video-1');
        expect(screen.getByTestId('frame-number')).toHaveTextContent('12');
        expect(screen.getByTestId('step')).toHaveTextContent('30');
        expect(contextRef.current?.videoFrame.frame_number).toBe(12);
    });

    it('resets player state when switching from one video to another', async () => {
        const videoA = getMockedVideoFrame({ id: 'video-a', frame_number: 0, frame_stride: 60, fps: 60 });
        const videoB = getMockedVideoFrame({ id: 'video-b', frame_number: 0, frame_stride: 15, fps: 30 });
        const { container, contextRef, setVideoFrame } = renderVideoPlayer(videoA);

        const videoElementA = container.querySelector('video');
        expect(videoElementA).not.toBeNull();
        if (videoElementA) {
            videoElementA.play = rs.fn().mockResolvedValue(undefined);
            videoElementA.pause = rs.fn();
        }

        await act(async () => {
            await contextRef.current?.videoControls.play();
            contextRef.current?.changeCurrentFrameIndex(45);
            contextRef.current?.changePlaybackRate(2);
            contextRef.current?.changeStep(10);
        });

        expect(screen.getByTestId('frame-number')).toHaveTextContent('45');
        expect(screen.getByTestId('step')).toHaveTextContent('10');
        expect(screen.getByTestId('playback-rate')).toHaveTextContent('2');
        expect(screen.getByTestId('is-playing')).toHaveTextContent('true');

        if (videoElementA) {
            Object.defineProperty(videoElementA, 'error', { value: { code: 3 }, configurable: true });
            fireEvent.error(videoElementA);
        }
        expect(contextRef.current?.videoError).toBe(3);

        setVideoFrame(videoB);

        expect(screen.getByTestId('video-id')).toHaveTextContent('video-b');
        expect(screen.getByTestId('frame-number')).toHaveTextContent('0');
        expect(screen.getByTestId('step')).toHaveTextContent('15');
        expect(screen.getByTestId('playback-rate')).toHaveTextContent('1');
        expect(screen.getByTestId('is-playing')).toHaveTextContent('false');
        expect(contextRef.current?.videoError).toBeNull();
        expect(container.querySelector('video')).not.toBe(videoElementA);
    });
});
