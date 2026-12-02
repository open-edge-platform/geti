// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import type { MediaOmePlane, OmeChannelSetting, OmeImageMetadata } from '@/api/types';
import { useQuery } from '@tanstack/react-query';
import { useProjectIdentifier } from 'hooks/use-project-identifier.hook';

import { getOmeRenderUrl } from '../../../shared/media-url.utils';
import {
    omeChannelViewQueryOptions,
    omeImageInfoQueryOptions,
    omeRenderBlobQueryOptions,
    useSetOmeChannelView,
} from './api/use-ome-queries';
import {
    isFloatOmePixelType,
    normalizeOmeChannelSettings,
    parseOmeChannels,
    type ParsedOmeChannelInfo,
} from './ome-metadata.utils';
import { selectOmeRenderTarget } from './ome-render.utils';

type OmeContextValue = {
    omeInfo: OmeImageMetadata | undefined;
    parsedChannels: ParsedOmeChannelInfo[];
    channelSettings: OmeChannelSetting[] | undefined;
    isLoadingMetadata: boolean;
    hasError: boolean;
    renderBlob: Blob | undefined;
    isFetchingRender: boolean;
    previewChannels: (settings: OmeChannelSetting[]) => void;
    commitChannels: (settings: OmeChannelSetting[]) => void;
};

const OmeContext = createContext<OmeContextValue | null>(null);

export const useOmeContext = () => useContext(OmeContext);

type OmeProviderContentProps = {
    omePlane: MediaOmePlane;
    children: ReactNode;
};

const OmeProviderContent = ({ omePlane, children }: OmeProviderContentProps) => {
    const projectId = useProjectIdentifier();
    const { saveChannelView } = useSetOmeChannelView(omePlane.id);

    const [activePreview, setActivePreview] = useState<OmeChannelSetting[] | null>(null);
    const [prevMediaId, setPrevMediaId] = useState(omePlane.id);
    const queuedPreviewRef = useRef<OmeChannelSetting[] | null>(null);
    const isFetchingRenderRef = useRef(false);

    if (prevMediaId !== omePlane.id) {
        setPrevMediaId(omePlane.id);
        setActivePreview(null);
    }

    useEffect(() => {
        queuedPreviewRef.current = null;
    }, [omePlane.id]);

    const infoQuery = useQuery(omeImageInfoQueryOptions(projectId, omePlane.id));
    const channelViewQuery = useQuery(omeChannelViewQueryOptions(projectId, omePlane.id));

    const omeInfo = infoQuery.data;
    const parsedChannels = useMemo(() => (omeInfo ? parseOmeChannels(omeInfo) : []), [omeInfo]);
    const savedSettings = useMemo(
        () =>
            omeInfo !== undefined && channelViewQuery.data !== undefined
                ? normalizeOmeChannelSettings(omeInfo, parsedChannels, channelViewQuery.data.settings)
                : undefined,
        [channelViewQuery.data, omeInfo, parsedChannels]
    );
    const effectiveChannels = activePreview ?? savedSettings;
    const isPreviewing = activePreview !== null;

    const renderUrl = useMemo(() => {
        if (omeInfo === undefined || effectiveChannels === undefined) {
            return null;
        }

        const { level, maxSize } = selectOmeRenderTarget(omeInfo, isPreviewing ? 'preview' : 'settled');

        return getOmeRenderUrl(projectId, {
            id: omePlane.id,
            z_index: omePlane.z_index,
            t_index: omePlane.t_index,
            level,
            maxSize,
            channels: effectiveChannels,
            isFloat: isFloatOmePixelType(omeInfo.pixel_type),
        });
    }, [effectiveChannels, isPreviewing, omeInfo, omePlane.id, omePlane.t_index, omePlane.z_index, projectId]);

    const renderQuery = useQuery({
        ...omeRenderBlobQueryOptions(omePlane.id, renderUrl),
        // Keep the previous plane/preview painted until the new PNG arrives, but never bleed across different images.
        placeholderData: (previousData, previousQuery) =>
            previousQuery?.queryKey[1] === omePlane.id ? previousData : undefined,
    });

    const isFetchingRenderQuery = renderQuery.isFetching;

    useEffect(() => {
        isFetchingRenderRef.current = isFetchingRenderQuery;

        // Flush the latest coalesced slider drag position once the single in-flight preview finishes.
        if (!isFetchingRenderQuery && queuedPreviewRef.current !== null) {
            const nextPreview = queuedPreviewRef.current;
            queuedPreviewRef.current = null;
            setActivePreview(nextPreview);
        }
    }, [isFetchingRenderQuery]);

    const previewChannels = useCallback((settings: OmeChannelSetting[]) => {
        if (isFetchingRenderRef.current) {
            queuedPreviewRef.current = settings;
            return;
        }

        setActivePreview(settings);
    }, []);

    const commitChannels = useCallback(
        (settings: OmeChannelSetting[]) => {
            queuedPreviewRef.current = null;
            saveChannelView(settings);
            setActivePreview(null);
        },
        [saveChannelView]
    );

    const isLoadingMetadata = infoQuery.isPending || channelViewQuery.isPending;
    const hasError = infoQuery.isError || channelViewQuery.isError || renderQuery.isError;
    const isFetchingRender = isLoadingMetadata || isFetchingRenderQuery;

    const value = useMemo<OmeContextValue>(
        () => ({
            omeInfo,
            parsedChannels,
            channelSettings: effectiveChannels,
            isLoadingMetadata,
            hasError,
            renderBlob: renderQuery.data,
            isFetchingRender,
            previewChannels,
            commitChannels,
        }),
        [
            commitChannels,
            effectiveChannels,
            hasError,
            isFetchingRender,
            isLoadingMetadata,
            omeInfo,
            parsedChannels,
            previewChannels,
            renderQuery.data,
        ]
    );

    return <OmeContext value={value}>{children}</OmeContext>;
};

type OmeProviderProps = {
    omePlane: MediaOmePlane | undefined;
    children: ReactNode;
};

export const OmeProvider = ({ omePlane, children }: OmeProviderProps) => {
    if (omePlane === undefined) {
        return <OmeContext value={null}>{children}</OmeContext>;
    }

    return <OmeProviderContent omePlane={omePlane}>{children}</OmeProviderContent>;
};
