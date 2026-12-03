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
    Heading,
    RangeSlider,
    Switch,
    Text,
    VisuallyHidden,
    type RangeValue,
} from '@geti-ui/ui';
import { uniq } from 'lodash-es';

import { getDefaultOmeIntensityRange, getOmeSliderStep, isFloatOmePixelType } from './ome-metadata.utils';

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
    const [draftRange, setDraftRange] = useState<RangeValue<number> | null>(null);

    const isFloat = isFloatOmePixelType(pixelType);
    const defaultRange = getDefaultOmeIntensityRange(pixelType);
    const validRange = intensityRange && intensityRange.min < intensityRange.max ? intensityRange : undefined;
    const minValue = Math.min(validRange?.min ?? defaultRange.min, setting.window_min);
    const maxValue = Math.max(validRange?.max ?? defaultRange.max, setting.window_max);
    const step = getOmeSliderStep(minValue, maxValue, isFloat);

    const range = draftRange ?? { start: setting.window_min, end: setting.window_max };

    const withWindow = ({ start, end }: RangeValue<number>): OmeChannelSetting => {
        const window_min = end > start ? start : Math.max(minValue, Math.min(start, maxValue - step));
        const window_max = end > start ? end : Math.min(maxValue, window_min + step);

        return { ...setting, window_min, window_max };
    };

    const colorOptions = uniq([setting.color.toUpperCase(), ...CHANNEL_COLORS]);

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
                onChange={setDraftRange}
                onChangeEnd={(nextRange) => {
                    setDraftRange(null);
                    onChange(withWindow(nextRange));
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
    onChange: (settings: OmeChannelSetting[]) => void;
};

export const OmeChannelsPopover = ({ channelsInfo, settings, pixelType, onChange }: OmeChannelsPopoverProps) => {
    const { t } = useTranslation();

    const replaceSetting = (updated: OmeChannelSetting) =>
        onChange(settings.map((setting) => (setting.channel === updated.channel ? updated : setting)));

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
                <Divider />
                <Content>
                    <Flex direction={'column'} gap={'size-200'}>
                        <Flex
                            direction={'column'}
                            gap={'size-200'}
                            UNSAFE_style={{ maxHeight: '50vh', overflowY: 'auto' }}
                        >
                            {settings.map((setting) => {
                                const info = channelsInfo.find(({ index }) => index === setting.channel);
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
