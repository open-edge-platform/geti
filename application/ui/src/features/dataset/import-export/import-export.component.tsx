// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { ExportDatasetConfig } from '@/components/export-dataset-config-dialog/export-dataset-config.component';
import { useTranslation } from '@/i18n';
import { Button, Item, Key, Menu, MenuTrigger, Text } from '@geti-ui/ui';
import { useOptionalDatasetViewsQuery } from 'hooks/api/dataset-views.hook';
import { useDatasetStatisticsQuery } from 'hooks/api/dataset.hook';
import { ENTIRE_DATASET_VIEW_ID, useDatasetViewId } from 'hooks/use-dataset-view-id.hook';
import { useOverlayTriggerState } from 'react-stately';

import { useImportDatasetDialogState } from '../providers/export-import-dataset-dialog-provider.component';
import { MainDatasetStatistics } from './export-dataset/dataset-statistics.component';
import { ImportDatasetToProject } from './import-dataset/Import-dataset-to-project.component';

export const ImportExport = () => {
    const { t } = useTranslation();
    const exportDialogState = useOverlayTriggerState({});
    const { datasetImportDialogState, setCurrentStep } = useImportDatasetDialogState();

    const [datasetViewId] = useDatasetViewId();
    const isDatasetView = datasetViewId !== ENTIRE_DATASET_VIEW_ID;
    const { data: datasetViews } = useOptionalDatasetViewsQuery(isDatasetView);
    const { data: statistics } = useDatasetStatisticsQuery();
    const datasetViewName = isDatasetView
        ? (datasetViews?.find(({ id }) => id === datasetViewId)?.name ?? t('dataset.views.deleted'))
        : undefined;

    const hasOmeImages = (statistics?.media_counts.ome_images ?? 0) > 0;
    const isExportDisabled = statistics === undefined || hasOmeImages;
    // Remount the menu item when the description slot appears so Spectrum wires aria-describedby.
    const exportItemKey = hasOmeImages ? 'export-ome-disabled' : 'export';
    const exportItemLabel = isDatasetView
        ? t('dataset.export.headingDatasetView')
        : t('dataset.importExport.exportItem');

    const handleMenuAction = (option: Key) => {
        switch (option) {
            case 'export':
                exportDialogState.open();
                break;

            case 'import':
                setCurrentStep('uploading');
                datasetImportDialogState.open();
                break;
        }
    };

    return (
        <>
            <MenuTrigger>
                <Button variant='secondary' aria-label='import export dataset'>
                    {t('dataset.importExport.trigger')}
                </Button>
                <Menu
                    onAction={handleMenuAction}
                    disabledKeys={isExportDisabled ? [exportItemKey] : []}
                    maxWidth={hasOmeImages ? 'size-3400' : undefined}
                >
                    <Item key={exportItemKey} textValue={exportItemLabel}>
                        <Text>{exportItemLabel}</Text>
                        {hasOmeImages && (
                            <Text
                                UNSAFE_style={{ fontSize: 'var(--spectrum-global-dimension-font-size-50)' }}
                                slot='description'
                            >
                                {t('dataset.importExport.exportOmeDisabledDescription')}
                            </Text>
                        )}
                    </Item>
                    <Item key='import'>{t('dataset.import.dialogHeading')}</Item>
                </Menu>
            </MenuTrigger>

            <ImportDatasetToProject />

            <ExportDatasetConfig
                datasetId={null}
                datasetViewId={datasetViewId}
                datasetViewName={datasetViewName}
                dialogState={exportDialogState}
                statistics={<MainDatasetStatistics />}
            />
        </>
    );
};
