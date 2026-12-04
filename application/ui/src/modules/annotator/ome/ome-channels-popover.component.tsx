// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react';

import type { OmeChannelInfo, OmeChannelSetting, OmeIntensityWindow } from '@/api/types';
import { useTranslation } from '@/i18n';
import {
    ActionButton,
    ColorSwatch,
    ColorSwatchPicker,
    Content,
    Dialog,
    DialogTrigger,
    Divider,
    Flex,
    Header,
    Heading,
    RangeSlider,
    Switch,
    Text,
    VisuallyHidden,
    type RangeValue,
} from '@geti-ui/ui';
import { uniq } from 'lodash-es';

import { getOmeChannelSliderBounds } from './ome-metadata.utils';

const CHANNEL_COLORS = ['#0000FF', '#00FF00', '#FF0000', '#00FFFF', '#FF00FF', '#FFFF00', '#FF8000', '#FFFFFF'];
const MAX_VISIBLE_SWATCHES = 4;

type ChannelRowProps = {
    name: string;
    intensityRange: OmeIntensityWindow | null | undefined;
    pixelType: string;
    setting: OmeChannelSetting;
    onChange: (setting: OmeChannelSetting) => void;
};

const ChannelRow = ({ name, intensityRange, pixelType, setting, onChange }: ChannelRowProps) => {
    const { t } = useTranslation();
    const [range, setRange] = useState<RangeValue<number>>({ start: setting.window_min, end: setting.window_max });
    const [prevWindow, setPrevWindow] = useState({ min: setting.window_min, max: setting.window_max });

    if (prevWindow.min !== setting.window_min || prevWindow.max !== setting.window_max) {
        setPrevWindow({ min: setting.window_min, max: setting.window_max });
        setRange({ start: setting.window_min, end: setting.window_max });
    }

    const { minValue, maxValue, step } = getOmeChannelSliderBounds(pixelType, intensityRange, setting);

    // React Spectrum allows both thumbs to meet (start === end), while the backend requires window_min < window_max.
    const clampRange = ({ start, end }: RangeValue<number>): RangeValue<number> => {
        if (end > start) {
            return { start, end };
        }

        if (start !== range.start && end - step >= minValue) {
            return { start: end - step, end };
        }

        const clampedStart = Math.max(minValue, Math.min(start, maxValue - step));

        return { start: clampedStart, end: Math.min(maxValue, clampedStart + step) };
    };

    const colorOptions = uniq([...CHANNEL_COLORS, setting.color.toUpperCase()]);

    return (
        <Flex direction={'column'} gap={'size-50'}>
            <Flex alignItems={'center'} justifyContent={'space-between'}>
                <Switch isSelected={setting.enabled} onChange={(enabled) => onChange({ ...setting, enabled })}>
                    {name}
                </Switch>

                <DialogTrigger type={'popover'} hideArrow>
                    <ActionButton isQuiet aria-label={`Change color of ${name}`}>
                        <ColorSwatch color={setting.color} size={'S'} />
                    </ActionButton>
                    <Dialog aria-label={'Channel color'}>
                        <Content>
                            <ColorSwatchPicker
                                aria-label={`Color of ${name}`}
                                value={setting.color}
                                size={'S'}
                                onChange={(color) =>
                                    onChange({ ...setting, color: color.toString('hex').toUpperCase() })
                                }
                            >
                                {colorOptions.map((color) => (
                                    <ColorSwatch key={color} color={color} />
                                ))}
                            </ColorSwatchPicker>
                        </Content>
                    </Dialog>
                </DialogTrigger>
            </Flex>

            <RangeSlider
                label={
                    <>
                        {t('annotator.ome.displayRange')}
                        <VisuallyHidden>{` (${name})`}</VisuallyHidden>
                    </>
                }
                minValue={minValue}
                maxValue={maxValue}
                step={step}
                value={range}
                onChange={(nextRange) => setRange(clampRange(nextRange))}
                onChangeEnd={(nextRange) => {
                    const clamped = clampRange(nextRange);
                    setRange(clamped);

                    if (clamped.start !== setting.window_min || clamped.end !== setting.window_max) {
                        onChange({ ...setting, window_min: clamped.start, window_max: clamped.end });
                    }
                }}
                isDisabled={!setting.enabled}
                width={'100%'}
            />
        </Flex>
    );
};

type OmeChannelsPopoverProps = {
    channelsInfo: OmeChannelInfo[];
    settings: OmeChannelSetting[];
    pixelType: string;
    isDefault: boolean;
    isResetting: boolean;
    onChange: (settings: OmeChannelSetting[]) => void;
    onReset: () => void;
};

export const OmeChannelsPopover = ({
    channelsInfo,
    settings,
    pixelType,
    isDefault,
    isResetting,
    onChange,
    onReset,
}: OmeChannelsPopoverProps) => {
    const { t } = useTranslation();

    const replaceSetting = (updated: OmeChannelSetting) =>
        onChange(settings.map((setting) => (setting.channel === updated.channel ? updated : setting)));

    const infoByIndex = new Map(channelsInfo.map((info) => [info.index, info]));
    const enabledChannels = settings.filter(({ enabled }) => enabled);
    const visibleSwatches = enabledChannels.slice(0, MAX_VISIBLE_SWATCHES);
    const overflowCount = enabledChannels.length - visibleSwatches.length;

    return (
        <DialogTrigger type={'popover'} placement={'top'}>
            <ActionButton isQuiet aria-label={'Channels'}>
                <Flex alignItems={'center'} gap={'size-75'} marginX={'size-100'}>
                    {visibleSwatches.map(({ channel, color }) => (
                        <ColorSwatch key={channel} color={color} size={'XS'} rounding={'full'} />
                    ))}
                    {overflowCount > 0 && <Text>{`+${overflowCount}`}</Text>}
                    <Text>{t('annotator.ome.channels')}</Text>
                </Flex>
            </ActionButton>

            <Dialog width={'size-4600'} aria-label={'Channels'}>
                <Heading>{t('annotator.ome.channels')}</Heading>
                <Header>
                    <ActionButton isQuiet isDisabled={isDefault || isResetting} onPress={onReset}>
                        {t('annotator.ome.resetToDefaults')}
                    </ActionButton>
                </Header>
                <Divider />
                <Content>
                    <Flex direction={'column'} gap={'size-200'}>
                        <Flex
                            direction={'column'}
                            gap={'size-200'}
                            UNSAFE_style={{ maxHeight: '50vh', overflowY: 'auto' }}
                        >
                            {settings.map((setting) => {
                                const info = infoByIndex.get(setting.channel);
                                const name =
                                    info?.name?.trim() ||
                                    t('annotator.ome.channelFallback', { index: setting.channel });

                                return (
                                    <ChannelRow
                                        key={setting.channel}
                                        name={name}
                                        intensityRange={info?.window}
                                        pixelType={pixelType}
                                        setting={setting}
                                        onChange={replaceSetting}
                                    />
                                );
                            })}
                        </Flex>
                        <Text>{t('annotator.ome.displayOnlyNote')}</Text>
                    </Flex>
                </Content>
            </Dialog>
        </DialogTrigger>
    );
};
