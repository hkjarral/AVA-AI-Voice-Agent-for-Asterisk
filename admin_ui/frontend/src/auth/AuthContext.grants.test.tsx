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

it.each(['replacement-session', null])('ignores a named password renewal completed after another tab selected %s', async next => {
    localStorage.setItem('token', 'original-session');
    const me = vi.spyOn(axios, 'get').mockImplementation(async (_url, config) => {
        const replacement = config?.headers?.Authorization === 'Bearer replacement-session';
        return {data: {username: replacement ? 'reader' : 'operator', role: replacement ? 'viewer' : 'admin',
            is_recovery: false, capabilities: replacement ? ['calls.read'] : ['config.read']}};
    });
    let finish!: (response: object) => void;
    const post = vi.spyOn(axios, 'post').mockImplementation(async url => url === '/api/auth/change-password'
        ? {data: {}} : new Promise(resolve => { finish = resolve; }));
    function Change() {
        const {changePassword} = useAuth();
        return <button onClick={() => void changePassword('fixture-old-password', 'fixture-new-password')}>Change</button>;
    }
    render(<AuthProvider><Identity/><Change/></AuthProvider>);
    await screen.findByText('Administrator');
    await act(async () => { fireEvent.click(screen.getByText('Change')); });
    expect(post.mock.calls.map(([url]) => url)).toEqual(['/api/auth/change-password', '/api/auth/login']);
    if (next) localStorage.setItem('token', next);
    else localStorage.removeItem('token');
    await act(async () => { window.dispatchEvent(new StorageEvent('storage', {key:'token', newValue:next})); });
    await act(async () => { finish({data:{access_token:'obsolete-renewal'}}); });
    expect(localStorage.getItem('token')).toBe(next);
    expect(screen.queryByText('Administrator')).toBeNull();
    expect(me.mock.calls.some(([, config]) => config?.headers?.Authorization === 'Bearer obsolete-renewal')).toBe(false);
});

it('retains a replacement session when an earlier identity lookup rejects before its storage event', async () => {
    localStorage.setItem('token', 'original-session');
    let fail!: (error: Error) => void;
    vi.spyOn(axios, 'get').mockImplementationOnce(() => new Promise((_resolve, reject) => { fail = reject; }))
        .mockResolvedValueOnce({data:{username:'reader', role:'viewer', capabilities:['calls.read']}});
    render(<AuthProvider><Identity/></AuthProvider>);
    localStorage.setItem('token', 'replacement-session');
    await act(async () => { fail(new Error('old identity unavailable')); });
    expect(localStorage.getItem('token')).toBe('replacement-session');
    act(() => window.dispatchEvent(new StorageEvent('storage', {key:'token', newValue:'replacement-session'})));
    await screen.findByText('calls.read');
});

it.each([true, false, undefined, 'true'])('requires an explicit API Docs flag on the active session (%s)', async flag => {
    function DocsAccess() {
        const { apiDocsEnabled, isAuthenticated, logout } = useAuth();
        return <button onClick={logout}>{isAuthenticated ? String(apiDocsEnabled) : 'signed out'}</button>;
    }
    localStorage.setItem('token', 'synthetic-session');
    const me = vi.spyOn(axios, 'get').mockResolvedValue({
        data: { username: 'admin', role: 'admin', capabilities: [], api_docs_enabled: flag },
    });
    try {
        render(<AuthProvider><DocsAccess /></AuthProvider>);
        fireEvent.click(await screen.findByText(String(flag === true)));
        expect(screen.getByText('signed out')).toBeDefined();
    } finally {
        me.mockRestore();
        localStorage.clear();
    }
});
