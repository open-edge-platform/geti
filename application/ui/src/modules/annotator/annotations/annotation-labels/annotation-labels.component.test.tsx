// Copyright (C) 2025 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { i18n } from '@/i18n';
import { fireEvent, screen } from '@testing-library/react';
import { getMockedAnnotationLabel, getMockedAnnotationLabelRef } from 'mocks/mock-labels';
import { render } from 'test-utils/render';

import * as actualLabels from '../../../../shared/labels' with { rstest: 'importActual' };
import type { AnnotationLabel, AnnotationLabelRef } from '../../../../shared/types';
import { AnnotationLabelsLayer, AnnotationLabelsPortal } from './annotation-labels-layer.component';
import { AnnotationLabels } from './annotation-labels.component';

// Resolve refs by returning a mock AnnotationLabel matching the ref id
rs.mock('../../../../shared/labels', () => {
    return {
        ...actualLabels,
        useLabelResolver: () => ({
            getLabel: () => undefined,
            resolveAnnotationLabel: (ref: AnnotationLabelRef): AnnotationLabel | undefined => {
                return getMockedAnnotationLabel({ id: ref.id, name: ref.id, color: '#FF0000' });
            },
        }),
    };
});

describe('AnnotationLabels', () => {
    const mockOnRemove = rs.fn();

    afterEach(() => {
        mockOnRemove.mockClear();
    });

    it('renders placeholder when no labels provided', () => {
        render(<AnnotationLabels labels={[]} onRemove={mockOnRemove} />);

        expect(screen.getByText('No label')).toBeInTheDocument();
    });

    it('keeps placeholder ARIA labels in English when its visible text is translated', () => {
        const original = i18n.t('labels.empty.noLabel');
        i18n.addResource('en', 'translation', 'labels.empty.noLabel', 'Translated placeholder');

        try {
            render(<AnnotationLabels labels={[]} onRemove={mockOnRemove} />);

            expect(screen.getByLabelText('label No label')).toHaveTextContent('Translated placeholder');
            expect(screen.getByLabelText('label No label background')).toBeInTheDocument();
            expect(screen.queryByLabelText('label Translated placeholder')).not.toBeInTheDocument();
        } finally {
            i18n.addResource('en', 'translation', 'labels.empty.noLabel', original);
        }
    });

    it('renders single label with name and color resolved from catalog', () => {
        const labelRef = getMockedAnnotationLabelRef({ id: 'label-1' });

        render(<AnnotationLabels labels={[labelRef]} onRemove={mockOnRemove} />);

        expect(screen.getByText('label-1')).toBeInTheDocument();

        const labelElement = screen.getByLabelText('label label-1 background');
        expect(labelElement).toHaveStyle({ '--label-color': '#FF0000' });
    });

    it('renders multiple labels horizontally', () => {
        const refs: AnnotationLabelRef[] = [
            getMockedAnnotationLabelRef({ id: 'label-1' }),
            getMockedAnnotationLabelRef({ id: 'label-2' }),
        ];

        render(<AnnotationLabels labels={refs} onRemove={mockOnRemove} />);

        expect(screen.getAllByText('label-1').length).toBeGreaterThan(0);
        expect(screen.getAllByText('label-2').length).toBeGreaterThan(0);
    });

    it('calls onRemove when close button clicked', () => {
        const labelRef = getMockedAnnotationLabelRef({ id: 'label-1' });

        render(<AnnotationLabels labels={[labelRef]} onRemove={mockOnRemove} />);

        const closeButton = screen.getByLabelText('Remove label-1');
        fireEvent.pointerDown(closeButton);

        expect(mockOnRemove).toHaveBeenCalledTimes(1);
        expect(mockOnRemove).toHaveBeenCalledWith('label-1');
    });

    it('does not render remove button when labels are non-removable', () => {
        const labelRef = getMockedAnnotationLabelRef({ id: 'label-1' });

        render(<AnnotationLabels labels={[labelRef]} onRemove={mockOnRemove} isRemovable={false} />);

        expect(screen.queryByLabelText('Remove label-1')).not.toBeInTheDocument();
    });

    it('portals HTML label anchor outside svg at annotation coordinates', () => {
        const labelRef = getMockedAnnotationLabelRef({ id: 'label-1' });

        render(
            <AnnotationLabelsLayer>
                <svg>
                    <AnnotationLabelsPortal>
                        <AnnotationLabels
                            labels={[labelRef]}
                            onRemove={mockOnRemove}
                            x={42}
                            y={84}
                            annotationId='ann-1'
                        />
                    </AnnotationLabelsPortal>
                </svg>
            </AnnotationLabelsLayer>
        );

        expect(document.querySelector('foreignObject')).not.toBeInTheDocument();

        const labelsAnchor = screen.getByLabelText('Annotation labels');
        expect(labelsAnchor.closest('svg')).toBeNull();
        expect(labelsAnchor).toHaveAttribute('data-annotation-labels', 'ann-1');
        expect(labelsAnchor).toHaveStyle({ '--label-x': '42px', '--label-y': '84px' });
    });

    it('hides the overlay container via CSS when AnnotationLabelsLayer isVisible is false', () => {
        const labelRef = getMockedAnnotationLabelRef({ id: 'label-1' });

        render(
            <AnnotationLabelsLayer isVisible={false}>
                <svg>
                    <AnnotationLabelsPortal>
                        <AnnotationLabels labels={[labelRef]} onRemove={mockOnRemove} />
                    </AnnotationLabelsPortal>
                </svg>
            </AnnotationLabelsLayer>
        );

        expect(screen.getByLabelText('Annotation labels').parentElement).toHaveStyle({ display: 'none' });
    });

    it('prevents event propagation on close button click through portal', () => {
        const labelRef = getMockedAnnotationLabelRef({ id: 'label-1' });
        const mockParentHandler = rs.fn();

        render(
            <AnnotationLabelsLayer>
                <svg onPointerDown={mockParentHandler}>
                    <AnnotationLabelsPortal>
                        <AnnotationLabels labels={[labelRef]} onRemove={mockOnRemove} />
                    </AnnotationLabelsPortal>
                </svg>
            </AnnotationLabelsLayer>
        );

        const closeButton = screen.getByLabelText('Remove label-1');
        fireEvent.pointerDown(closeButton);

        expect(mockOnRemove).toHaveBeenCalled();
        // Parent handler should not be called due to stopPropagation
        expect(mockParentHandler).not.toHaveBeenCalled();
    });

    it('renders labels in correct order', () => {
        const labelRefs: AnnotationLabelRef[] = [
            getMockedAnnotationLabelRef({ id: 'label-1' }),
            getMockedAnnotationLabelRef({ id: 'label-2' }),
        ];

        render(<AnnotationLabels labels={labelRefs} onRemove={mockOnRemove} />);

        const firstLabel = screen.getByLabelText('label label-1 background');
        const secondLabel = screen.getByLabelText('label label-2 background');

        expect(firstLabel).toBeInTheDocument();
        expect(secondLabel).toBeInTheDocument();

        expect(firstLabel.parentElement).toBe(secondLabel.parentElement);
    });

    it('applies correct border radius for first and last labels', () => {
        const refs: AnnotationLabelRef[] = [
            getMockedAnnotationLabelRef({ id: 'label-1' }),
            getMockedAnnotationLabelRef({ id: 'label-2' }),
            getMockedAnnotationLabelRef({ id: 'label-3' }),
        ];

        render(<AnnotationLabels labels={refs} onRemove={mockOnRemove} />);

        const firstLabel = screen.getByLabelText('label label-1 background');
        const middleLabel = screen.getByLabelText('label label-2 background');
        const lastLabel = screen.getByLabelText('label label-3 background');

        // First label should have top-left rounded
        expect(firstLabel).toHaveStyle({
            '--border-top-left': 'var(--spectrum-global-dimension-size-50)',
            '--border-top-right': '0',
        });
        // Middle label should have no rounded corners
        expect(middleLabel).toHaveStyle({ '--border-top-left': '0', '--border-top-right': '0' });
        // Last label should have top-right rounded
        expect(lastLabel).toHaveStyle({
            '--border-top-left': '0',
            '--border-top-right': 'var(--spectrum-global-dimension-size-50)',
        });
    });

    it('applies bottom corners when useBottomCorners is true', () => {
        const labelRefs: AnnotationLabelRef[] = [
            getMockedAnnotationLabelRef({ id: 'label-1' }),
            getMockedAnnotationLabelRef({ id: 'label-2' }),
        ];

        render(<AnnotationLabels labels={labelRefs} onRemove={mockOnRemove} useBottomCorners />);

        const firstLabel = screen.getByLabelText('label label-1 background');
        const lastLabel = screen.getByLabelText('label label-2 background');

        // First label should have bottom-left rounded
        expect(firstLabel).toHaveStyle({
            '--border-bottom-left': 'var(--spectrum-global-dimension-size-50)',
            '--border-bottom-right': '0',
        });
        // Last label should have bottom-right rounded
        expect(lastLabel).toHaveStyle({
            '--border-bottom-left': '0',
            '--border-bottom-right': 'var(--spectrum-global-dimension-size-50)',
        });
    });
});
