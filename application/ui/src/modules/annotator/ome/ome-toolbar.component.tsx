// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useMemo, useState } from 'react';

import type { MediaOmePlane, OmeChannelSetting } from '@/api/types';
import { useTranslation } from '@/i18n';
import { Flex, Slider } from '@geti-ui/ui';
import { throttle } from 'lodash-es';

import { Toolbar } from '../shell/toolbar-container/toolbar-container.component';
import { useOmeChannelPreview, useOmeChannelView, useSetOmeChannelView } from './api/use-ome-queries';
import { OmeChannelsPopover } from './ome-channels-popover.component';

const PREVIEW_THROTTLE_MS = 150;

type PlaneSliderProps = {
    label: string;
    index: number;
    size: number;
    onChange: (index: number) => void;
};

// Moves the thumb smoothly while dragging and switches the plane on release.
const PlaneSlider = ({ label, index, size, onChange }: PlaneSliderProps) => {
    const [draftValue, setDraftValue] = useState<number | null>(null);
    const value = draftValue ?? index;

    return (
        <Slider
            label={label}
            minValue={0}
            maxValue={size - 1}
            value={value}
            onChange={setDraftValue}
            onChangeEnd={(nextIndex) => {
                setDraftValue(null);
                if (nextIndex !== index) {
                    onChange(nextIndex);
                }
            }}
            getValueLabel={(current) => `${current + 1} / ${size}`}
            isFilled
            flex={1}
        />
    );
};

type OmeToolbarProps = {
    plane: MediaOmePlane;
    onSelectPlane: (plane: MediaOmePlane) => void;
};

export const OmeToolbar = ({ plane, onSelectPlane }: OmeToolbarProps) => {
    const { t } = useTranslation();
    const { omeInfo, parsedChannels, savedSettings } = useOmeChannelView(plane.id);
    const saveChannelView = useSetOmeChannelView(plane.id);
    const [previewSettings, setPreview] = useOmeChannelPreview(plane.id);

    const previewChannels = useMemo(
        () => throttle((settings: OmeChannelSetting[]) => setPreview(settings), PREVIEW_THROTTLE_MS),
        [setPreview]
    );

    useEffect(
        () => () => {
            previewChannels.cancel();
            setPreview(null);
        },
        [previewChannels, setPreview]
    );

    const channelSettings = previewSettings ?? savedSettings;

    if (omeInfo === undefined || channelSettings === undefined) {
        return null;
    }

    const commitChannels = (settings: OmeChannelSetting[]) => {
        previewChannels.cancel();
        saveChannelView(settings);
        setPreview(null);
    };

    return (
        <Toolbar.Container>
            <Toolbar.Section>
                <Flex alignItems={'end'} gap={'size-300'} marginX={'size-100'}>
                    {omeInfo.size_z > 1 && (
                        <PlaneSlider
                            label={t('annotator.ome.zSlice')}
                            index={plane.z_index}
                            size={omeInfo.size_z}
                            onChange={(z_index) => onSelectPlane({ ...plane, z_index })}
                        />
                    )}
                    {omeInfo.size_t > 1 && (
                        <PlaneSlider
                            label={t('annotator.ome.timePoint')}
                            index={plane.t_index}
                            size={omeInfo.size_t}
                            onChange={(t_index) => onSelectPlane({ ...plane, t_index })}
                        />
                    )}
                    <OmeChannelsPopover
                        channelsInfo={parsedChannels}
                        settings={channelSettings}
                        pixelType={omeInfo.pixel_type}
                        onPreview={previewChannels}
                        onCommit={commitChannels}
                    />
                </Flex>
            </Toolbar.Section>
        </Toolbar.Container>
    );
};
