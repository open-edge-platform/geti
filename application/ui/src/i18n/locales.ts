// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { Resource } from 'i18next';

import bn from './locales/bn.json';
import de from './locales/de.json';
import en from './locales/en.json';
import es from './locales/es.json';
import fr from './locales/fr.json';
import hi from './locales/hi.json';
import id from './locales/id.json';
import it from './locales/it.json';
import ja from './locales/ja.json';
import nl from './locales/nl.json';
import pl from './locales/pl.json';
import pt from './locales/pt.json';
import ru from './locales/ru.json';
import zhCN from './locales/zh-CN.json';
import zhHK from './locales/zh-HK.json';
import zhMO from './locales/zh-MO.json';
import zhTW from './locales/zh-TW.json';

export const DEFAULT_LANGUAGE = 'en';
// Roboflow import strings use the default language until localized.
type Catalog = Omit<typeof en, 'roboflowImport'> & Partial<Pick<typeof en, 'roboflowImport'>>;

export const resources: Resource = {
    [DEFAULT_LANGUAGE]: { translation: en },
    bn: { translation: bn satisfies Catalog },
    de: { translation: de satisfies Catalog },
    es: { translation: es satisfies Catalog },
    fr: { translation: fr satisfies Catalog },
    hi: { translation: hi satisfies Catalog },
    id: { translation: id satisfies Catalog },
    it: { translation: it satisfies Catalog },
    ja: { translation: ja satisfies Catalog },
    nl: { translation: nl satisfies Catalog },
    pl: { translation: pl satisfies Catalog },
    pt: { translation: pt satisfies Catalog },
    ru: { translation: ru satisfies Catalog },
    'zh-CN': { translation: zhCN satisfies Catalog },
    'zh-HK': { translation: zhHK satisfies Catalog },
    'zh-MO': { translation: zhMO satisfies Catalog },
    'zh-TW': { translation: zhTW satisfies Catalog },
};

export const SUPPORTED_LANGUAGES = Object.keys(resources);
