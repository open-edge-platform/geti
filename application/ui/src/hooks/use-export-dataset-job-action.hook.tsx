// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useActionState } from 'react';

import { isString } from 'lodash-es';

import { useSubmitJob } from './api/jobs/jobs.hook';
import { useExportDataset } from './storage/use-export-dataset.hook';
import { useProjectIdentifier } from './use-project-identifier.hook';

type FormValues = {
    labels: string[];
    export_format: string;
    destination: string;
    dataset_id: string | null;
    dataset_view_id: string | null;
    include_unannotated: boolean;
};

const initialState: FormValues = {
    labels: [],
    dataset_id: null,
    dataset_view_id: null,
    export_format: 'geti',
    destination: 'zip',
    include_unannotated: true,
};

type useExportDatasetJobActionProps = {
    datasetId: string | null;
    datasetViewId: string | null;
    onSuccess: () => void;
};

export const useExportDatasetJobAction = ({ datasetId, datasetViewId, onSuccess }: useExportDatasetJobActionProps) => {
    const projectId = useProjectIdentifier();
    const exportJobMutation = useSubmitJob();
    const { addLsExportId } = useExportDataset();

    return useActionState<FormValues, FormData>(async (_prevState, formData) => {
        const options: FormValues = {
            labels: formData.getAll('labels').filter(isString),
            export_format: String(formData.get('export_format')),
            destination: String(formData.get('destination') ?? 'zip'),
            include_unannotated: formData.get('include_unannotated') === 'on',
            dataset_id: datasetId,
            // 'dataset_id' and 'dataset_view_id' are mutually exclusive in the backend
            dataset_view_id: datasetId === null ? datasetViewId : null,
        };

        // Only sent for the Hugging Face destination; the token is submitted once with the
        // request and is never stored or logged client-side.
        const hfDestination =
            options.destination === 'huggingface'
                ? {
                      repository_owner: String(formData.get('hf_repository_owner') ?? ''),
                      dataset_name: String(formData.get('hf_dataset_name') ?? ''),
                      private: String(formData.get('hf_visibility') ?? 'private') === 'private',
                      license: String(formData.get('hf_license') ?? '') || undefined,
                      api_key: String(formData.get('hf_api_key') ?? ''),
                  }
                : undefined;

        const { job_id } = await exportJobMutation.mutateAsync({
            body: {
                project_id: projectId,
                dataset_id: options.dataset_id,
                dataset_view_id: options.dataset_view_id,
                job_type: 'export_dataset',
                parameters: {
                    export_format: options.export_format,
                    filters: {
                        labels: options.labels,
                        include_unannotated: options.include_unannotated,
                    },
                    destination: options.destination,
                    ...(hfDestination !== undefined ? { hf_destination: hfDestination } : {}),
                },
            },
        });

        addLsExportId(job_id, datasetId);
        onSuccess();

        return options;
    }, initialState);
};
