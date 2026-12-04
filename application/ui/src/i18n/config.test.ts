// Copyright (C) 2025-2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { createI18nInstance, LANGUAGE_STORAGE_KEY } from './config';
import { resources } from './locales';

const setNavigatorLanguage = (language: string) => {
    Object.defineProperty(window.navigator, 'language', { value: language, configurable: true });
    Object.defineProperty(window.navigator, 'languages', { value: [language], configurable: true });
};

describe('createI18nInstance', () => {
    afterEach(() => {
        localStorage.clear();
        setNavigatorLanguage('en-US');
    });

    it('is initialized and can translate synchronously', () => {
        const instance = createI18nInstance({ lng: 'en' });

        expect(instance.isInitialized).toBe(true);
        expect(instance.t('common.labels.dataset')).toBe('Dataset');
    });

    it('does not touch language storage when a language is pinned', () => {
        createI18nInstance({ lng: 'en' });

        expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBeNull();
    });

    it('prefers the stored language over the navigator language', () => {
        localStorage.setItem(LANGUAGE_STORAGE_KEY, 'zh-TW');
        setNavigatorLanguage('zh-CN');

        expect(
            createI18nInstance({
                supportedLngs: ['en', 'zh-TW', 'zh-CN'],
            }).language
        ).toBe('zh-TW');
    });

    it.each(['en', 'en-US', 'en-GB'])('renders English for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.language).toBe('en');
        expect(instance.resolvedLanguage).toBe('en');
        expect(instance.t('common.labels.dataset')).toBe('Dataset');
        expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('en');
    });

    it.each(['not a language', '---', ''])('renders English for unsupported browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('en');
        expect(instance.t('common.labels.dataset')).toBe('Dataset');
    });

    it.each(['de', 'de-DE', 'de-AT', 'de-CH'])('renders German for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('de');
        expect(instance.t('common.labels.dataset')).toBe('Datensatz');
        expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('de');
    });

    it.each(['bn', 'bn-BD', 'bn-IN'])('renders Bengali for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('bn');
        expect(instance.t('common.labels.dataset')).toBe('ডেটাসেট');
        expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('bn');
    });

    it.each([
        [1, '1 Ergebnis jede Sekunde'],
        [2, '1 Ergebnis alle 2 Sekunden'],
    ])('interpolates German rate-limit interval %i', (count, expected) => {
        const instance = createI18nInstance({ lng: 'de' });

        expect(instance.t('inference.sinks.rateLimit.oneSamplePerSeconds', { count })).toBe(expected);
    });

    it.each(['fr', 'fr-FR', 'fr-BE', 'fr-CA', 'fr-CH'])('renders French for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('fr');
        expect(instance.t('common.labels.dataset')).toBe('Jeu de données');
    });

    it.each([0, 1, 2, 1_000_000])('uses the French plural forms for %i', (count) => {
        const instance = createI18nInstance({ lng: 'fr' });

        expect(instance.t('project.list.count', { count })).toBe(`${count} projet${count < 2 ? '' : 's'}`);
    });

    it.each(['nl', 'nl-NL', 'nl-BE'])('renders Dutch for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('nl');
        expect(instance.t('common.labels.images')).toBe('Afbeeldingen');
    });

    it.each(['id', 'id-ID'])('renders Indonesian for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('id');
        expect(instance.t('common.labels.images')).toBe('Gambar');
        expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('id');
    });

    it.each([0, 1, 2, 1_000_000])('uses the Indonesian plural form for %i', (count) => {
        const instance = createI18nInstance({ lng: 'id' });

        expect(instance.t('project.list.count', { count })).toBe(`${count} proyek`);
    });

    it.each(['ja', 'ja-JP'])('renders Japanese for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('ja');
        expect(instance.t('common.labels.dataset')).toBe('データセット');
        expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('ja');
    });

    it.each(['zh', 'zh-CN', 'zh-Hant-HK'])('renders Simplified Chinese for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('zh-CN');
        expect(instance.t('common.labels.dataset')).toBe('数据集');
    });

    it.each(['zh-TW'])('renders Traditional Chinese (Taiwan) for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('zh-TW');
        expect(instance.t('common.labels.dataset')).toBe('資料集');
    });

    it.each(['zh-HK'])('renders Traditional Chinese (Hong Kong) for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('zh-HK');
        expect(instance.t('common.labels.dataset')).toBe('數據集');
    });

    it.each(['zh-MO'])('renders Traditional Chinese (Macau) for browser language %s', (language) => {
        setNavigatorLanguage(language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('zh-MO');
        expect(instance.t('common.labels.dataset')).toBe('數據集');
    });

    it.each(['klingon', 'not a language'])('renders English for unsupported stored language %s', (language) => {
        localStorage.setItem(LANGUAGE_STORAGE_KEY, language);
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('en');
        expect(instance.t('common.labels.dataset')).toBe('Dataset');
    });

    it('renders the stored Simplified Chinese language', () => {
        localStorage.setItem(LANGUAGE_STORAGE_KEY, 'zh-CN');
        const instance = createI18nInstance();

        expect(instance.resolvedLanguage).toBe('zh-CN');
        expect(instance.t('common.labels.dataset')).toBe('数据集');
    });

    it('renders German for a pinned regional language', () => {
        const instance = createI18nInstance({ lng: 'de-DE' });

        expect(instance.resolvedLanguage).toBe('de');
        expect(instance.t('common.labels.dataset')).toBe('Datensatz');
    });

    it('renders Japanese for a pinned regional language', () => {
        const instance = createI18nInstance({ lng: 'ja-JP' });

        expect(instance.resolvedLanguage).toBe('ja');
        expect(instance.t('common.labels.dataset')).toBe('データセット');
    });

    it('renders English for a pinned unsupported language', () => {
        const instance = createI18nInstance({ lng: 'klingon' });

        expect(instance.resolvedLanguage).toBe('en');
        expect(instance.t('common.labels.dataset')).toBe('Dataset');
    });
});

describe('English fallback', () => {
    it('uses English for missing translations in a newly registered language', () => {
        const instance = createI18nInstance({
            lng: 'zh-TW',
            supportedLngs: ['en', 'zh-TW'],
            resources: {
                en: resources.en,
                'zh-TW': { translation: { common: { labels: { dataset: 'TW dataset' } } } },
            },
        });

        expect(instance.t('common.labels.dataset')).toBe('TW dataset');
        expect(instance.t('navigation.models')).toBe('Models');
    });
});
