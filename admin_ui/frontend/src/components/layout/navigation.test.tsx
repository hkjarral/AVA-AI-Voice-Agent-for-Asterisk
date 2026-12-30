// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, useLocation } from 'react-router-dom';
import '@testing-library/jest-dom/vitest';
import AppShell from './AppShell';
import axios from 'axios';
vi.mock('axios');
import { NAV } from './nav';
import { canVisitPage } from '../../auth/pageAccess';
import snapshot from './nav.snapshot.json';
const access = vi.hoisted(() => ({
    user: { username: 'fixture', role: 'admin' },
    hadExistingSession: false,
    get hadNavigationPreferences() {
        return Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i)).some(key =>
            key?.startsWith('ava.')
        );
    },
    isAdmin: true,
    apiDocsEnabled: false,
    capabilities: ['calls.read', 'config.read'],
    logout: vi.fn(),
}));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => access }));
vi.mock('../../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'light', cycleTheme: vi.fn() }) }));
function Path() {
    return <output>{useLocation().pathname}</output>;
}
const mount = (path = '/') =>
    render(
        <MemoryRouter initialEntries={[path]}>
            <AppShell>
                <Path />
            </AppShell>
        </MemoryRouter>
    );
let mobile = false;
beforeEach(() => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:true}});
    localStorage.clear();
    mobile = false;
    access.hadExistingSession = false;
    access.isAdmin = true;
    access.apiDocsEnabled = false;
    access.capabilities = ['calls.read', 'config.read'];
    vi.stubGlobal('matchMedia', (q: string) => ({
        matches: mobile && q.includes('767'),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
    }));
});
it('keeps historical destinations directly linked or covered by explicit compatibility routes', () => {
    const compatibility = ['/wizard', '/llm', '/barge-in', '/mcp', '/asterisk'];
    for (const entry of snapshot) {
        // The old external Swagger link requires an Authorization header a new tab cannot send.
        const path = entry.path === '/docs' ? '/reference/api' : entry.path;
        expect(NAV.some(group => group.items.some(item => item.path === path)) || compatibility.includes(path)).toBe(true);
    }
});
it('fresh preferences survive remounts and active ancestors always open', async () => {
    const u = userEvent.setup();
    const app = mount();
    const toggle = screen.getByRole('button', { name: 'System' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await u.click(toggle);
    app.unmount();
    const next = mount();
    expect(screen.getByRole('button', { name: 'System' })).toHaveAttribute('aria-expanded', 'true');
    await u.click(screen.getByRole('button', { name: 'System' }));
    next.unmount();
    mount('/changes');
    expect(screen.getByRole('link', { name: 'Change history' })).toBeVisible();
});
it.each(['stored key', 'existing session'])('opens all groups on upgrade with %s', kind => {
    if (kind === 'stored key') localStorage.setItem('ava.existing', 'true');
    else access.hadExistingSession = true;
    mount();
    for (const name of ['System', 'Developer'])
        expect(screen.getByRole('button', { name })).toHaveAttribute('aria-expanded', 'true');
});
it('uses an accessible overlay on a narrow viewport, closes on Escape and navigation', async () => {
    mobile = true;
    const u = userEvent.setup();
    mount();
    expect(screen.queryByRole('navigation', { name: 'Main navigation' })).toBeNull();
    const open = screen.getByRole('button', { name: 'Open navigation' });
    await u.click(open);
    const dialog = screen.getByRole('dialog', { name: 'Navigation' });
    expect(within(dialog).getByRole('navigation')).toBeVisible();
    await u.keyboard('{Shift>}{Tab}{/Shift}');
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    await u.keyboard('{Escape}');
    expect(open).toHaveFocus();
    await u.click(open);
    await u.click(screen.getByRole('link', { name: 'Agents' }));
    expect(screen.queryByRole('dialog', { name: 'Navigation' })).toBeNull();
    expect(screen.getByText('/agents')).toBeVisible();
});
it.each(['Control', 'Meta'])('%s+K filters links then opens Ask AVA with an editable question', async key => {
    const u = userEvent.setup();
    mount();
    const trigger = screen.getByRole('button', { name: /Search or ask AVA/i });
    trigger.focus();
    fireEvent.keyDown(window, { key: 'k', [key === 'Meta' ? 'metaKey' : 'ctrlKey']: true });
    const input = screen.getByRole('textbox', { name: 'Search or ask AVA' });
    await u.type(input, 'Sponsor');
    expect(
        within(screen.getByRole('dialog', { name: 'Command Palette' })).getByRole('link', { name: /Sponsor/ })
    ).toHaveAttribute('rel', 'noopener noreferrer');
    await u.clear(input);
    await u.type(input, 'something quite unusual');
    await u.keyboard('{Enter}');
    expect(screen.getByRole('textbox', { name: 'Question' })).toHaveValue('something quite unusual');
    await u.keyboard('{Escape}');
    await u.click(trigger);
    await u.keyboard('{Escape}');
    expect(trigger).toHaveFocus();
});
it('filters viewer navigation and search by the same grant', async () => {
    access.isAdmin = false;
    access.capabilities = ['config.read'];
    const u = userEvent.setup();
    mount();
    expect(screen.queryByRole('link', { name: 'Call history' })).toBeNull();
    await u.click(screen.getByRole('button', { name: 'Search or ask AVA' }));
    await u.type(screen.getByRole('textbox', { name: 'Search or ask AVA' }), 'Call History');
    expect(screen.getByText('No matching pages')).toBeVisible();
    expect(screen.queryByRole('button', { name: /Ask AVA:/ })).toBeNull();
});

it('lets a submitted Home prompt use the same drawer and call API as a typed question', async () => {
    const send = vi.spyOn(axios, 'post').mockResolvedValue({data:{text:'Fixture answer',evidence:[],not_observed:[],model:null}});
    try {
        const {openAskAva} = await import('../assistant/AskAvaDrawer');
        mount();
        await (await import('@testing-library/react')).act(async()=>openAskAva({question:'  What changed?  ',submit:true}));
        expect(await screen.findByText('Fixture answer')).toBeVisible();
        expect(send).toHaveBeenCalledWith('/api/assistant/ask',{question:'What changed?'},{signal:expect.any(AbortSignal)});
    } finally {send.mockRestore();}
});

it('offers Knowledge under Configuration with the configuration read grant',()=>{
    expect(NAV.find(group=>group.title==='Configuration')?.items).toContainEqual(
        expect.objectContaining({path:'/knowledge',label:'Knowledge',required:'config.read'}));
});

it.each([
    [true, true, true],
    [true, false, false],
    [false, true, false],
    [false, false, false],
])('gates API Docs in navigation, search and direct routes (admin=%s, enabled=%s)', async (admin, enabled, visible) => {
    access.isAdmin = admin;
    access.apiDocsEnabled = enabled;
    const user = userEvent.setup();
    mount();
    const link = screen.queryByRole('link', { name: 'API Docs' });
    expect(Boolean(link)).toBe(visible);
    if (link) expect(link).toHaveAttribute('href', '/reference/api');
    expect(Boolean(screen.queryByRole('link', { name: 'Help' }))).toBe(admin);
    expect(canVisitPage('/reference/api', access)).toBe(visible);
    expect(canVisitPage('/REFERENCE/API/', access)).toBe(visible);
    await user.click(screen.getByRole('button', { name: 'Search or ask AVA' }));
    await user.type(screen.getByRole('textbox', { name: 'Search or ask AVA' }), 'swagger');
    expect(Boolean(screen.queryByRole('button', { name: /API Docs/ }))).toBe(visible);
    expect(within(screen.getByRole('dialog')).queryByRole('link', { name: /API Docs/ })).toBeNull();
});
