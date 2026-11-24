// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import axios, {AxiosError} from 'axios';
import { afterEach, expect, it, vi } from 'vitest';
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


afterEach(() => {cleanup();vi.restoreAllMocks();localStorage.clear();});

it('changes the verified principal when a different browser tab switches accounts', async () => {
    localStorage.setItem('token','first-test-session');
    vi.spyOn(axios,'get').mockResolvedValueOnce({data:{username:'first',role:'admin',capabilities:[]}})
        .mockResolvedValueOnce({data:{username:'second',role:'viewer',capabilities:['calls.read']}});
    render(<AuthProvider><Identity/></AuthProvider>);
    await screen.findByText('Administrator');
    localStorage.setItem('token','second-test-session');
    act(()=>window.dispatchEvent(new StorageEvent('storage',{key:'token',newValue:'second-test-session'})));
    expect(screen.queryByText('Administrator')).toBeNull();
    await screen.findByText('calls.read');
});

it('ignores an expired request from a previous principal but ends the current rejected session', async () => {
    localStorage.setItem('token','current-test-session');
    vi.spyOn(axios,'get').mockResolvedValue({data:{username:'reader',role:'viewer',capabilities:['calls.read']}});
    render(<AuthProvider><Identity/></AuthProvider>);
    await screen.findByText('calls.read');
    async function rejected(bearer:string) {
        await act(async()=>{
            await expect(axios.request({url:'/api/fake',headers:{Authorization:'Bearer '+bearer},adapter:async config=>{
                throw new AxiosError('Unauthorized','ERR_BAD_REQUEST',config,{}, {status:401,statusText:'Unauthorized',config,headers:{},data:{}});
            }})).rejects.toThrow('Unauthorized');
        });
    }
    await rejected('previous-test-session');
    expect(screen.getByText('calls.read')).toBeDefined();
    await rejected('current-test-session');
    expect(screen.queryByText('calls.read')).toBeNull();
});
