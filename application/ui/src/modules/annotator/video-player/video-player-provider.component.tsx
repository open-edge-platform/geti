// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import {
    createContext,
    Dispatch,
    ReactNode,
    RefObject,
    SetStateAction,
    use,
    useCallback,
    useEffect,
    useLayoutEffect,
    useMemo,
    useRef,
    useState,
} from 'react';

import type { MediaVideoFrame } from '@/api/types';
import { VisuallyHidden } from '@geti-ui/ui';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { getMediaBinaryUrl } from '../../../shared/media-url.utils';
import { useVideoControls, VideoControls } from './use-video-controls';
import { VideoPlayerErrorReason } from './video-player-error';

type VideoPlayerContextProps = {
    videoRef: RefObject<HTMLVideoElement | null>;

    isMuted: boolean;
    toggleMute: () => void;

    videoFrame: MediaVideoFrame;

    playbackRate: number;
    changePlaybackRate: (rate: number) => void;

    videoControls: VideoControls;

    changeCurrentFrameIndex: (index: number) => void;

    step: number;
    changeStep: Dispatch<SetStateAction<number>>;

    videoError: VideoPlayerErrorReason | null;
};

const useSynchronizeVideoTimeWithVideoFrame = ({
    videoFrame,
    videoRef,
    onUpdateCurrentFrameIndex,
}: {
    videoRef: RefObject<HTMLVideoElement | null>;
    videoFrame: MediaVideoFrame | undefined;
    onUpdateCurrentFrameIndex: (index: number) => void;
}) => {
    const previousVideoFrameRef = useRef<MediaVideoFrame | undefined>(videoFrame);

    /*
     * This part is responsible for updating video time on the initial load when the frame number is not 0.
     * In that case we need to move the video to the correct frame number.
     * */
    useLayoutEffect(() => {
        if (videoFrame?.frame_number == undefined || videoFrame?.fps === undefined || videoRef.current === null) {
            return;
        }

        if (videoFrame.frame_number === 0 || videoFrame.fps <= 0) {
            return;
        }

        const videoElement = videoRef.current;
        const seekToInitialFrame = () => {
            if (videoFrame.frame_number > 0 && videoElement.currentTime === 0) {
                videoElement.currentTime = (videoFrame.frame_number + 1) / videoFrame.fps;
            }
        };

        // If metadata is already loaded (readyState >= HAVE_METADATA == 1), seek immediately.
        if (videoElement.readyState >= 1) {
            seekToInitialFrame();
            return;
        }

        // Otherwise wait for metadata to load before seeking.
        const handleLoadedMetadata = () => {
            seekToInitialFrame();
        };

        videoElement.addEventListener('loadedmetadata', handleLoadedMetadata, { once: true });

        return () => {
            videoElement.removeEventListener('loadedmetadata', handleLoadedMetadata);
        };
    }, [videoFrame?.id, videoFrame?.frame_number, videoFrame?.fps, videoRef]);

    useEffect(() => {
        if (videoFrame === undefined) {
            previousVideoFrameRef.current = undefined;
            return;
        }

        if (videoRef.current === null) {
            return;
        }

        const isDifferentVideo = previousVideoFrameRef.current?.id !== videoFrame.id;
        const isDifferentFrame = previousVideoFrameRef.current?.frame_number !== videoFrame.frame_number;

        if (isDifferentVideo || isDifferentFrame) {
            previousVideoFrameRef.current = videoFrame;
            onUpdateCurrentFrameIndex(videoFrame.frame_number);

            if (!isDifferentVideo && videoFrame.fps > 0) {
                videoRef.current.currentTime = (videoFrame.frame_number + 1) / videoFrame.fps;
            }
        }
    }, [videoFrame, videoRef, onUpdateCurrentFrameIndex]);
};

const VideoPlayerContext = createContext<VideoPlayerContextProps | null>(null);

type VideoPlayerProviderProps = {
    children: ReactNode;
    videoFrame: MediaVideoFrame | undefined;
    changeSelectedMediaItem: (media: MediaVideoFrame) => void;
};

export const VideoPlayerProvider = ({ children, videoFrame, changeSelectedMediaItem }: VideoPlayerProviderProps) => {
    const projectId = useProjectIdentifier();
    const videoRef = useRef<HTMLVideoElement>(null);
    const [isMuted, setIsMuted] = useState<boolean>(false);
    const [playbackRate, setPlaybackRate] = useState<number>(1);
    const [currentFrameIndex, setCurrentFrameIndex] = useState<number>(videoFrame?.frame_number ?? 0);
    const [step, setStep] = useState<number>(videoFrame?.frame_stride ?? 1);
    const [videoError, setVideoError] = useState<VideoPlayerErrorReason | null>(null);
    const [prevVideoId, setPrevVideoId] = useState<string | undefined>(videoFrame?.id);

    if (prevVideoId !== videoFrame?.id) {
        setPrevVideoId(videoFrame?.id);
        setCurrentFrameIndex(videoFrame?.frame_number ?? 0);
        setStep(videoFrame?.frame_stride ?? 1);
        setPlaybackRate(1);
        setVideoError(null);
    }

    useSynchronizeVideoTimeWithVideoFrame({
        videoRef,
        videoFrame,
        onUpdateCurrentFrameIndex: setCurrentFrameIndex,
    });

    const playingVideoFrame: MediaVideoFrame | undefined = useMemo(() => {
        if (videoFrame === undefined) {
            return undefined;
        }

        return {
            ...videoFrame,
            frame_number: currentFrameIndex,
        };
    }, [currentFrameIndex, videoFrame]);

    const videoControls = useVideoControls({
        step,
        videoRef,
        videoFrame: playingVideoFrame,
        selectVideoFrame: changeSelectedMediaItem,
        changeCurrentFrameIndex: setCurrentFrameIndex,
    });

    const toggleMute = useCallback(() => {
        setIsMuted((prevIsMuted) => {
            const nextIsMuted = !prevIsMuted;

            if (videoRef.current === null) {
                return nextIsMuted;
            }

            videoRef.current.muted = nextIsMuted;

            return nextIsMuted;
        });
    }, []);

    const changePlaybackRate = useCallback(
        (rate: number) => {
            const previousRate = playbackRate;
            if (videoRef.current === null) {
                return;
            }

            try {
                setPlaybackRate(rate);
                videoRef.current.playbackRate = rate;
            } catch {
                setPlaybackRate(previousRate);
            }
        },
        [playbackRate]
    );

    const handleEnded = () => {
        if (videoRef.current === null) {
            return;
        }
        videoControls.pause();
        videoRef.current.currentTime = 0;
    };

    const value = useMemo<VideoPlayerContextProps | null>(
        () =>
            playingVideoFrame !== undefined
                ? {
                      videoFrame: playingVideoFrame,
                      videoRef,
                      videoControls,

                      toggleMute,
                      isMuted,

                      playbackRate,
                      changePlaybackRate,

                      changeCurrentFrameIndex: setCurrentFrameIndex,

                      step,
                      changeStep: setStep,

                      videoError,
                  }
                : null,
        [playingVideoFrame, videoControls, toggleMute, isMuted, playbackRate, changePlaybackRate, step, videoError]
    );

    return (
        <VideoPlayerContext value={value}>
            {children}
            {playingVideoFrame !== undefined && (
                <VisuallyHidden>
                    <video
                        key={playingVideoFrame.id}
                        ref={videoRef}
                        src={getMediaBinaryUrl(projectId, playingVideoFrame.id)}
                        width={playingVideoFrame.width}
                        height={playingVideoFrame.height}
                        preload={'auto'}
                        onEnded={handleEnded}
                        onError={(event) => {
                            setVideoError(event.currentTarget.error?.code ?? null);
                        }}
                        muted
                    />
                </VisuallyHidden>
            )}
        </VideoPlayerContext>
    );
};

export const useVideoPlayer = () => {
    const context = use(VideoPlayerContext);

    if (context === null) {
        throw new Error('useVideoPlayer must be used within a VideoPlayerProvider');
    }
    return context;
};

export const useVideoPlayerContext = () => {
    return use(VideoPlayerContext);
};
