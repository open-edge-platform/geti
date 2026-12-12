// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import type { RoboflowUniverseSource } from '@/api/types';

import { Link } from '../../platform/components/link.component';

export const getRoboflowDatasetName = ({ workspace, project, version }: RoboflowUniverseSource) =>
    `${workspace} / ${project} · v${version}`;

export const RoboflowDatasetLink = ({ source }: { source: RoboflowUniverseSource }) => {
    const workspace = encodeURIComponent(source.workspace);
    const project = encodeURIComponent(source.project);

    return (
        <Link
            href={`https://universe.roboflow.com/${workspace}/${project}/dataset/${source.version}`}
            target='_blank'
            rel='noopener noreferrer'
        >
            {getRoboflowDatasetName(source)}
        </Link>
    );
};
