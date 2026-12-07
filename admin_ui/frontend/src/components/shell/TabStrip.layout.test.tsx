// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { TabStrip } from './TabStrip';

describe('TabStrip inside a flex column', () => {
    it('never shrinks away when a sibling fills the column', () => {
        render(<MemoryRouter><TabStrip label="Call sections" tabs={[{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }]} /></MemoryRouter>);
        const strip = screen.getByRole('tablist', { name: 'Call sections' });
        expect(strip.className.split(' ')).toContain('shrink-0');
        expect(strip.className.split(' ')).toContain('overflow-x-auto');
    });
});
