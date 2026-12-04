// Copyright (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { matchQuery } from '@tanstack/react-query';

import { omeAllAnnotatedPlanesQueryOptions } from './use-ome-queries';

describe('omeAllAnnotatedPlanesQueryOptions', () => {
    it('is refreshed by the /planes invalidation done when annotations are saved', () => {
        const invalidatedKey = [
            'get',
            '/api/projects/{project_id}/dataset/media/{media_id}/planes',
            { params: { path: { project_id: 'project-1', media_id: 'media-1' } } },
        ];
        const { queryKey } = omeAllAnnotatedPlanesQueryOptions('project-1', 'media-1');

        expect(queryKey).toEqual(invalidatedKey);
        expect(matchQuery({ queryKey: invalidatedKey }, { queryKey } as never)).toBe(true);
        expect(matchQuery({ queryKey: invalidatedKey }, { queryKey: ['get', 'other'] } as never)).toBe(false);
    });
});
