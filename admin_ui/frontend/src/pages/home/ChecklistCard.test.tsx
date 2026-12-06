// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, it, expect, vi } from 'vitest';
import { ChecklistCard } from './ChecklistCard';
import type { Checklist } from './types';

function show(states: Record<string, 'done' | 'todo' | 'unknown'>, admin: boolean, dismissed = false) {
    const items: Checklist['items'] = Object.entries(states).map(([id, state]) => ({
        id, label: id, detail: id + ' detail', href: '/' + id, state,
    }));
    return render(<MemoryRouter><ChecklistCard value={{ items, dismissed }} canEdit={admin}
        dismiss={vi.fn()} busy={false} /></MemoryRouter>);
}

describe.each([false, true])('checklist with editor access %s', admin => {
    it('hides past setup and unavailable-only observations without requiring dismissal', () => {
        const old = show({ provider: 'unknown', pbx: 'done', test_call: 'done', chat: 'unknown' }, admin);
        expect(screen.queryByText('Getting started')).not.toBeInTheDocument();
        old.unmount();
        show({ provider: 'unknown', test_call: 'unknown' }, admin);
        expect(screen.queryByText('Getting started')).not.toBeInTheDocument();
    });
    it('shows a confirmed outstanding item on new and established installations', () => {
        for (const testCall of ['unknown', 'done'] as const) {
            const tree = show({ provider: 'unknown', agent: 'todo', test_call: testCall }, admin);
            expect(screen.getByText('Getting started')).toBeInTheDocument();
            expect(screen.getByText('agent')).toBeInTheDocument();
            expect(screen.queryByText('provider')).not.toBeInTheDocument();
            expect(Boolean(screen.queryByRole('link', { name: 'Set up' }))).toBe(admin);
            expect(Boolean(screen.queryByRole('button', { name: 'Dismiss checklist' }))).toBe(admin);
            tree.unmount();
        }
        show({ agent: 'todo' }, admin, true);
        expect(screen.queryByText('Getting started')).not.toBeInTheDocument();
    });
});
