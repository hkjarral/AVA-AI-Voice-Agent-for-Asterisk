// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import axios from 'axios';
import { expect, it, vi } from 'vitest';
import { AuthProvider, useAuth } from './AuthContext';

function Identity() {
    const { isAdmin, capabilities, logout } = useAuth();
    return (
        <>
            <output>{isAdmin ? 'Administrator' : capabilities.join(',')}</output>
            <button onClick={logout}>Log out</button>
        </>
    );
}

it('publishes only grants from the verified session and clears them on logout', async () => {
    localStorage.setItem('token', 'synthetic-session');
    const me = vi
        .spyOn(axios, 'get')
        .mockResolvedValue({ data: { username: 'reader', role: 'viewer', capabilities: ['calls.read'] } });
    try {
        render(
            <AuthProvider>
                <Identity />
            </AuthProvider>
        );
        expect(await screen.findByText('calls.read')).toBeDefined();
        fireEvent.click(screen.getByText('Log out'));
        expect(screen.queryByText('calls.read')).toBeNull();
    } finally {
        me.mockRestore();
        localStorage.clear();
    }
});
