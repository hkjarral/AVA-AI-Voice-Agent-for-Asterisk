// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { ApplicationRoutes } from './App';

const viewer = vi.hoisted(() => ({
    user: { username: 'observer', role: 'viewer' },
    isAdmin: false,
    capabilities: ['calls.read', 'config.read'],
    isAuthenticated: true,
    loading: false,
    logout: vi.fn(),
}));
vi.mock('./auth/AuthContext', () => ({ useAuth: () => viewer, AuthProvider: ({ children }: any) => children }));
vi.mock('axios');
vi.mock('./hooks/useTheme', () => ({ useTheme: () => ({ theme: 'system', cycleTheme: vi.fn() }) }));
beforeEach(() => vi.clearAllMocks());

it.each(['/yaml', '/agents/new', '/users', '/logs', '/wizard'])(
    'refuses %s before a page or setup probe loads',
    async path => {
        render(
            <MemoryRouter initialEntries={[path]}>
                <ApplicationRoutes />
            </MemoryRouter>
        );
        expect(await screen.findByText("You don't have access to this page")).toBeTruthy();
        expect(screen.queryByRole('link', { name: 'Environment' })).toBeNull();
        expect(screen.queryByRole('link', { name: 'Users & Roles' })).toBeNull();
        expect(screen.getByRole('link', { name: 'Call History' })).toBeTruthy();
        expect(axios.get).not.toHaveBeenCalled();
    }
);
it('displays a read-only dashboard without fetching admin endpoints', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { components: { ai_engine: { state: 'ready' } } } });
    render(
        <MemoryRouter>
            <ApplicationRoutes />
        </MemoryRouter>
    );
    expect(await screen.findByText('ready')).toBeTruthy();
    expect(vi.mocked(axios.get).mock.calls.map(([url]) => url)).toEqual(['/api/system/live-status']);
});
it('opens Ask AVA from header and palette, with only permitted destinations', async () => {
    render(
        <MemoryRouter initialEntries={['/users']}>
            <ApplicationRoutes />
        </MemoryRouter>
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Ask AVA' }));
    expect(screen.getByRole('dialog', { name: 'Ask AVA' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(screen.queryByRole('button', { name: /Environment/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Ask AVA.*Assistant/ }));
    expect(screen.getByRole('dialog', { name: 'Ask AVA' })).toBeTruthy();
});
