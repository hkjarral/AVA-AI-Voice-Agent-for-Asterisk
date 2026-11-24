// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import CommandPalette from './CommandPalette';

const access = vi.hoisted(() => ({ isAdmin: false, capabilities: [] as string[] }));
vi.mock('../auth/AuthContext', () => ({ useAuth: () => access }));

function Location() {
    const { pathname, search } = useLocation();
    return <output>{pathname + search}</output>;
}

it.each([
    { role: 'administrator', admin: true, capabilities: [], allowed: true },
    { role: 'configuration reader', admin: false, capabilities: ['config.read'], allowed: true },
    { role: 'calls-only reader', admin: false, capabilities: ['calls.read'], allowed: false },
])('applies topology access to the $role command palette', ({ admin, capabilities, allowed }) => {
    access.isAdmin = admin;
    access.capabilities = capabilities;
    render(<MemoryRouter initialEntries={['/help']}><CommandPalette /><Location /></MemoryRouter>);
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    const input = screen.getByRole('textbox', { name: 'Search or ask AVA' });
    fireEvent.change(input, { target: { value: 'Live System Topology' } });
    const hit = screen.queryByRole('button', { name: /^Live System Topology/i });
    if (allowed) {
        expect(hit).toBeTruthy();
        fireEvent.keyDown(input, { key: 'Enter' });
        expect(screen.getByText('/?view=topology')).toBeTruthy();
    } else {
        expect(hit).toBeNull();
    }
});
