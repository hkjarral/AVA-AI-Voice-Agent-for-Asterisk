// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import EnvPage from './EnvPage';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';

vi.mock('axios');
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ token: 'synthetic-A', loading: false }) }));
vi.mock('sonner', () => ({ toast: { custom: vi.fn(), success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() } }));

const plan = [{ service: 'ai_engine', method: 'recreate', endpoint: '/api/system/containers/ai_engine/restart' }];
const noPending = { checked_at: 'x', pending: false, count: 0, variables: [], containers_to_restart: [], unknown_containers: [] };
const pending = { checked_at: 'x', pending: true, count: 4, containers_to_restart: ['ai_engine'], unknown_containers: [], variables: [
    { name: 'LOG_LEVEL', containers: ['ai_engine'], change: 'changed', secret: false },
    { name: 'OPENAI_API_KEY', containers: ['ai_engine'], change: 'changed', secret: true },
    { name: 'NEW_FLAG', containers: ['ai_engine'], change: 'added', secret: false },
    { name: 'OLD_FLAG', containers: ['ai_engine'], change: 'removed', secret: false },
] };
let pendingReply: unknown = noPending;

beforeEach(() => {
    vi.resetAllMocks();
    pendingReply = noPending;
    window.history.replaceState(null, '', '/env');
    Element.prototype.scrollIntoView = vi.fn();
    vi.mocked(axios.get).mockImplementation(async (url: string) => {
        if (url === '/api/config/env') return { data: { CALL_HISTORY_TOOL_REDACTION_MODE: 'strict', OPENAI_API_KEY: { set: true }, LOCAL_LLM_VOICE_PREAMBLE: 'Be brief.' } };
        if (url === '/api/config/env/status') return { data: { pending_restart: true, apply_plan: plan } };
        if (url === '/api/config/env/pending') return { data: pendingReply };
        if (url === '/api/system/docker/overview') return { data: { calls_in_progress: 3, calls_in_progress_known: true } };
        if (url === '/api/config/yaml') return { data: { providers: {} } };
        if (url === '/api/config') return { data: { providers: {} } };
        throw new Error('Unexpected fixture GET: ' + url);
    });
    vi.mocked(axios.post).mockResolvedValue({ data: { status: 'success' } });
});

const mount = () => render(<MemoryRouter><ConfirmDialogProvider><EnvPage/></ConfirmDialogProvider></MemoryRouter>);

it('shows the header line and actions, and no metric cards', async () => {
    mount();
    expect(await screen.findByText('Changes to environment variables require a service restart')).toBeVisible();
    expect(screen.getByText('Asterisk: managed on Asterisk')).toBeVisible();
    expect(screen.getByText('Provider keys: managed on Providers')).toBeVisible();
    const titleRow = document.querySelector('[data-page-title-row]') as HTMLElement;
    for (const name of ['Setup wizard', 'Refresh', 'Save Changes', 'Apply changes']) expect(within(titleRow).getByRole('button', { name })).toBeInTheDocument();
    expect(screen.queryAllByRole('article')).toHaveLength(0);
    for (const name of ['AI Engine', 'Local AI Server', 'System']) expect(screen.getByRole('tab', { name })).toBeInTheDocument();
});

it('hides the pending banner when B4 reports no differences', async () => {
    mount();
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/config/env/pending', expect.anything()));
    expect(screen.queryByRole('region', { name: 'Saved changes not applied' })).toBeNull();
});

it('shows the pending banner with names and +N, and differences without values', async () => {
    pendingReply = pending;
    mount();
    const banner = await screen.findByRole('region', { name: 'Saved changes not applied' });
    expect(within(banner).getByText('4 variables saved, not applied:')).toBeVisible();
    expect(banner).toHaveTextContent(/not applied: LOG_LEVEL, OPENAI_API_KEY, \S+, \+1\. The running AI Engine still uses the previous values\./);
    expect(within(banner).queryAllByRole('button', { name: / help$/ })).toEqual([]);
    expect(within(banner).getByRole('button', { name: 'Apply changes' })).toBeVisible();
    fireEvent.click(within(banner).getByRole('button', { name: 'Show differences' }));
    const rows = within(banner).getAllByRole('row');
    expect(rows).toHaveLength(5);
    expect(within(rows[2]).getByText('OPENAI_API_KEY')).toBeVisible();
    expect(within(rows[2]).getByText('Saved differs from running')).toBeVisible();
    expect(within(rows[3]).getByText('Saved, not in the running container')).toBeVisible();
    expect(within(rows[4]).getByText('Removed, still in the running container')).toBeVisible();
    expect(banner.textContent).not.toMatch(/sk-|Be brief/);
});

it('scrolls with section chips per tab, without a help glyph', async () => {
    mount();
    const chips = await screen.findByRole('navigation', { name: 'Form sections' });
    expect(within(chips).getAllByRole('button').map(b => b.textContent)).toEqual(['Asterisk', 'Keys', 'Credentials', 'Email', 'Health', 'Network', 'Local AI', 'Logging', 'Diagnostics']);
    expect(screen.queryByRole('button', { name: 'Section links help' })).toBeNull();
    fireEvent.click(within(chips).getByRole('button', { name: 'Email' }));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
    expect(document.getElementById('env-email')).toBeInTheDocument();
    const asteriskHost = screen.getByRole('textbox', { name: 'Asterisk Host' });
    expect(asteriskHost).toHaveAttribute('readonly');
    expect(screen.getByRole('link', { name: 'Asterisk Host — Managed on Asterisk' })).toHaveTextContent('Managed on Asterisk');
    fireEvent.click(screen.getByRole('tab', { name: 'Local AI Server' }));
    const local = screen.getByRole('navigation', { name: 'Form sections' });
    expect(within(local).getAllByRole('button').map(b => b.textContent)).toEqual(['Server bind', 'Runtime & logging', 'STT', 'TTS', 'LLM', 'Advanced LLM']);
    for (const id of ['env-server-bind', 'env-runtime', 'env-stt', 'env-tts', 'env-llm', 'env-advanced-llm']) expect(document.getElementById(id)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Voice Preamble — Managed on Models → Runtime' })).toHaveAttribute('href', '/models?tab=runtime');
    fireEvent.click(screen.getByRole('tab', { name: 'System' }));
    const system = screen.getByRole('navigation', { name: 'Form sections' });
    for (const chip of within(system).getAllByRole('button')) {
        const id = ['env-time-zone', 'env-auth', 'env-admin-server', 'env-health-urls', 'env-call-history', 'env-database-export', 'env-backfill',
            'env-outbound', 'env-permissions', 'env-docker-build'][within(system).getAllByRole('button').indexOf(chip)];
        expect(document.getElementById(id)).toBeInTheDocument();
    }
});

it('keeps provider keys read-only as a list with Set pills and Edit links', async () => {
    mount();
    const edit = await screen.findByRole('link', { name: /^Edit OpenAI.* on Providers$/ });
    expect(edit).toHaveAttribute('href', '/providers');
    const keys = screen.getByRole('list', { name: 'Cloud provider API keys' });
    expect(within(keys).getAllByText(/^(Set|Not set)$/).length).toBe(keys.querySelectorAll(':scope > li').length);
    expect(screen.queryAllByRole('button', { name: /key help$/ })).toEqual([]);
    expect(screen.queryByRole('textbox', { name: /OPENAI_API_KEY/ })).toBeNull();
});

it('Apply asks first with the containers, calls in progress and downtime', async () => {
    mount();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Apply changes' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Apply changes' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Apply changes?')).toBeVisible();
    expect(within(dialog).getByText('ai_engine')).toBeVisible();
    expect(within(dialog).getByText('3')).toHaveClass('text-destructive');
    expect(within(dialog).getByText('About a minute per container')).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Apply changes' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/restart?force=false&recreate=true', {}, expect.anything()));
});
