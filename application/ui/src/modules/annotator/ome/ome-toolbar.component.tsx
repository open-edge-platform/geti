// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import type { MediaOmePlane } from '@/api/types';
import { useTranslation } from '@/i18n';
import { Flex, Slider } from '@geti-ui/ui';

import { Toolbar } from '../shell/toolbar-container/toolbar-container.component';
import { useOmeChannelView, useOmeChannelViewMutations } from './api/use-ome-queries';
import { OmeChannelsPopover } from './ome-channels-popover.component';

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
    const { omeInfo, savedSettings, isDefault } = useOmeChannelView(plane.id);
    const { saveChannelView, resetChannelView, isResetting } = useOmeChannelViewMutations(plane.id);

    const hasZSlider = plane.size_z > 1;
    const hasTSlider = plane.size_t > 1;
    const hasChannels = omeInfo !== undefined && savedSettings !== undefined;

    if (!hasZSlider && !hasTSlider && !hasChannels) {
        return null;
    }

    return (
        <Toolbar.Container>
            <Toolbar.Section>
                <Flex alignItems={'end'} gap={'size-300'} marginX={'size-100'}>
                    {hasZSlider && (
                        <PlaneSlider
                            label={t('annotator.ome.zSlice')}
                            index={plane.z_index}
                            size={plane.size_z}
                            onChange={(z_index) => onSelectPlane({ ...plane, z_index })}
                        />
                    )}
                    {hasTSlider && (
                        <PlaneSlider
                            label={t('annotator.ome.timePoint')}
                            index={plane.t_index}
                            size={plane.size_t}
                            onChange={(t_index) => onSelectPlane({ ...plane, t_index })}
                        />
                    )}
                    {hasChannels && (
                        <OmeChannelsPopover
                            channelsInfo={omeInfo.channels ?? []}
                            settings={savedSettings}
                            pixelType={omeInfo.pixel_type}
                            isDefault={isDefault}
                            isResetting={isResetting}
                            onChange={saveChannelView}
                            onReset={resetChannelView}
                        />
                    )}
                </Flex>
            </Toolbar.Section>
        </Toolbar.Container>
    );
};
