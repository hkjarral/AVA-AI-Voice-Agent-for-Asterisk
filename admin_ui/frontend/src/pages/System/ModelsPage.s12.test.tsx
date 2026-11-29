// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import axios, { type AxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ModelsPage from './ModelsPage';
import LLMPage from '../Advanced/LLMPage';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';

vi.mock('axios', async importActual => {
    const actual = await importActual<typeof import('axios')>();
    return { default: { ...actual.default, get: vi.fn(), post: vi.fn(), delete: vi.fn(), isAxiosError: actual.default.isAxiosError } };
});
vi.mock('../../hooks/useLiveStatus', () => ({ useLiveStatus: () => ({ snapshot: null, loading: false, connected: true, mode: 'stream', error: null }) }));
vi.mock('../../hooks/useRestartRequired', () => ({ useRestartRequired: () => ({ restartRequired: false, refetch: vi.fn() }) }));
vi.mock('../Advanced/LLMPage', async importActual => {
    const actual = await importActual<typeof import('../Advanced/LLMPage')>();
    return { default: (props: { scope?: 'all' | 'defaults' | 'local' }) => props.scope === 'local' ? <section aria-label="Local LLM form">Local LLM scope</section> : <actual.default {...props}/> };
});

const details = {
    gpu: { runtime_detected: false, runtime_usable: false, source: 'nvidia-smi' },
    models: {
        stt: { backend: 'vosk', path: '/app/models/stt/vosk-small', loaded: true, display: 'Vosk small' },
        llm: { path: '/app/models/llm/phi.gguf', loaded: false, display: 'phi.gguf', config: {}, prompt_fit: {}, auto_context: {}, tool_capability: {} },
        tts: { backend: 'piper', path: '/app/models/tts/lessac.onnx', loaded: true, display: 'Lessac' },
    },
};

const catalog = {
    stt: [
        { id: 'vosk-small', name: 'Vosk small', language: 'en-US', backend: 'vosk', size_mb: 40, size_display: '40 MB', model_path: 'vosk-small', download_url: 'https://huggingface.co/a/b/resolve/main/x.zip' },
        { id: 'whisper-big', name: 'Whisper big', language: 'en-US', backend: 'vosk', size_mb: 3000, size_display: '3 GB', model_path: 'whisper-big', download_url: 'https://huggingface.co/a/c/resolve/main/y.zip' },
        { id: 'vosk-fr', name: 'Vosk French', language: 'fr-FR', backend: 'vosk', size_mb: 50, size_display: '50 MB', model_path: 'vosk-fr', download_url: 'https://huggingface.co/a/d/resolve/main/z.zip' },
    ],
    tts: [
        { id: 'lessac', name: 'Lessac', language: 'en-US', backend: 'piper', size_mb: 60, size_display: '60 MB', model_path: 'lessac.onnx', download_url: 'https://huggingface.co/a/e/resolve/main/l.onnx' },
        { id: 'amy', name: 'Amy', language: 'en-US', backend: 'piper', size_mb: 60, size_display: '60 MB', model_path: 'amy.onnx', download_url: 'https://huggingface.co/a/f/resolve/main/a.onnx' },
        { id: 'ryan', name: 'Ryan', language: 'en-US', backend: 'piper', size_mb: 60, size_display: '60 MB', model_path: 'ryan.onnx', download_url: 'https://huggingface.co/a/g/resolve/main/r.onnx' },
    ],
    llm: [],
};

const fitRow = (type: string, id: string, extra: Record<string, unknown>) => ({
    id, type, name: id, backend: 'vosk', size_bytes: 40 * 1024 ** 2, language: 'en-US', languages: ['en-US'], gender: null, speaker: null,
    description: null, quality: null, quality_label: null, recommended: false, download_url: null, source_page_url: 'https://huggingface.co/a/b',
    installed: false, active: false, fit: { status: 'fits', label: 'Fits · 40 MB' }, ...extra,
});

const fit = {
    stt: { free_disk_bytes: 40 * 1024 ** 3, container_memory_available_bytes: 2 * 1024 ** 3, gpu_available: false, models: [
        fitRow('stt', 'vosk-small', { recommended: true, installed: true, active: true, quality_label: 'Faster' }),
        fitRow('stt', 'whisper-big', { fit: { status: 'needs_ram', label: 'Needs 4 GB RAM · 2.0 GB available' } }),
        fitRow('stt', 'vosk-fr', { languages: ['fr-FR'], language: 'fr-FR' }),
    ] },
    tts: { free_disk_bytes: 40 * 1024 ** 3, container_memory_available_bytes: 2 * 1024 ** 3, gpu_available: false, models: [
        fitRow('tts', 'lessac', { installed: true, active: true }),
        fitRow('tts', 'amy', { installed: true }),
        fitRow('tts', 'ryan', {}),
    ] },
};

let downloads: unknown[] = [];
function mockApi(calls: number | null = 0) {
    vi.mocked(axios.get).mockImplementation(async (url: string, config?: AxiosRequestConfig) => {
        if (url === '/api/system/live-status') return { data: { components: { local_ai_server: { state: 'ready', freshness: 'fresh', details } } } };
        if (url === '/api/system/health') return { data: { local_ai_server: { status: 'connected', details } } };
        if (url === '/api/local-ai/models') return { data: { stt: { vosk: [{ name: 'vosk-small', path: '/app/models/stt/vosk-small', size_mb: 40 }] },
            tts: { piper: [{ name: 'lessac.onnx', path: '/app/models/tts/lessac.onnx', size_mb: 60 }, { name: 'amy.onnx', path: '/app/models/tts/amy.onnx', size_mb: 60 }] }, llm: [] } };
        if (url === '/api/local-ai/capabilities') return { data: { stt: {}, tts: {} } };
        if (url === '/api/config/env') return { data: { GPU_AVAILABLE: 'false' } };
        if (url === '/api/wizard/local/available-models') return { data: { catalog, language_names: { 'en-US': 'English (US)', 'fr-FR': 'French' }, region_names: {} } };
        if (url === '/api/wizard/local/download-progress') return { data: { running: false } };
        if (url === '/api/local-ai/catalog/fit') return { data: fit[(config?.params?.type ?? 'stt') as 'stt' | 'tts'] ?? { ...fit.stt, models: [] } };
        if (url === '/api/local-ai/downloads') return { data: { downloads } };
        if (url === '/api/system/docker/overview') return { data: { host: { cpu_count: 4 }, calls_in_progress: calls, calls_in_progress_known: calls !== null,
            containers: [{ name: 'local_ai_server', stats_available: true, cpu_percent: 12, memory_bytes: 3 * 1024 ** 3 }] } };
        if (url === '/api/custom-models') return { data: { enabled: true, models: [] } };
        throw new Error(`unmocked ${url}`);
    });
    vi.mocked(axios.post).mockResolvedValue({ data: {} });
}

function Search() { return <output data-testid="search">{useLocation().search}</output>; }
const mount = (route = '/models') => render(<MemoryRouter initialEntries={[route]}><ConfirmDialogProvider><ModelsPage/><Search/></ConfirmDialogProvider></MemoryRouter>);

beforeEach(() => { vi.clearAllMocks(); downloads = []; vi.spyOn(console, 'error').mockImplementation(() => {}); });
afterEach(() => { vi.restoreAllMocks(); });

it('renders header, four cards and the Runtime tab with the moved local LLM form', async () => {
    mockApi();
    mount();
    expect(await screen.findByText('Local AI server reachable')).toBeVisible();
    for (const fact of ['CPU', 'no GPU', 'STT loaded', 'LLM not loaded', 'TTS loaded']) expect(screen.getAllByText(fact)[0]).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Models' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Models' }).closest('[data-page-title-row]')?.nextElementSibling).toHaveTextContent('Local AI server');
    const cards = ['Server', 'Hardware', 'Loaded models', 'Model storage'].map(name => screen.getByRole('region', { name }));
    expect(within(cards[0]).getByText('Reachable')).toBeVisible();
    expect(within(cards[0]).getByText(/^Checked \d+ s ago$/)).toBeVisible();
    expect(await within(cards[1]).findByText('12%')).toBeVisible();
    expect(within(cards[1]).getByText('LLM not recommended on CPU')).toBeVisible();
    // One rule drives the card rows, the runtime headings and the header facts (D96).
    const rowBadge = (label: string) => within(within(cards[2]).getByText(label).parentElement as HTMLElement).getByText(/^(Loaded|Not loaded)$/);
    expect(rowBadge('STT')).toHaveTextContent('Loaded');
    expect(rowBadge('STT').className).toMatch(/text-success/);
    expect(rowBadge('LLM')).toHaveTextContent('Not loaded');
    expect(rowBadge('LLM').className).toMatch(/text-danger/);
    expect(within(cards[2]).getByText('Vosk small')).toBeVisible();
    expect(within(cards[2]).getByText('phi.gguf')).toBeVisible();
    expect(within(cards[2]).queryByText(/minimal mode/i)).toBeNull();
    expect(within(cards[1]).getByText('CPU use')).toBeVisible();
    expect(within(cards[2]).getByText('Change the active model on the Runtime tab.')).toBeVisible();
    expect(await within(cards[3]).findByText('40 GB')).toBeVisible();
    for (const caption of ['Installed', 'On disk', 'Free']) expect(within(cards[3]).getByText(caption)).toBeVisible();
    expect(within(cards[3]).getByText(/^\d+ TTS$/)).toBeVisible();
    for (const [block, label] of [['runtime-stt', 'STTLoaded'], ['runtime-llm', 'LLMNot loaded'], ['runtime-tts', 'TTSLoaded']]) {
        expect(document.getElementById(block)?.textContent).toBe(label);
    }
    expect(within(document.getElementById('runtime-llm') as HTMLElement).getByText('Not loaded').className).toMatch(/text-danger/);
    expect(screen.getByRole('tab', { name: 'Runtime' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('region', { name: 'Local LLM form' })).toBeVisible();
});

it('shows a minimal-mode LLM gap in amber on the heading and the Loaded models card', async () => {
    const withConfig = details as typeof details & { config?: { runtime_mode: string } };
    withConfig.config = { runtime_mode: 'minimal' };
    try {
        mockApi();
        mount();
        await screen.findByText('Local AI server reachable');
        const heading = document.getElementById('runtime-llm') as HTMLElement;
        expect(within(heading).getByText('Minimal mode')).toBeVisible();
        expect(within(heading).getByText('Not loaded').className).toMatch(/text-brand-text/);
        const card = screen.getByRole('region', { name: 'Loaded models' });
        expect(within(within(card).getByText('LLM').parentElement as HTMLElement).getByText('Not loaded').className).toMatch(/text-brand-text/);
        expect(screen.getAllByText('LLM not loaded')[0]).toBeVisible();
    } finally {
        delete withConfig.config;
    }
});

it('keeps the V1 header actions and no help glyphs on cards or runtime headings', async () => {
    mockApi();
    mount();
    await screen.findByText('Local AI server reachable');
    expect(screen.getByRole('link', { name: 'Configure' })).toHaveAttribute('href', '/env');
    expect(screen.getByRole('link', { name: 'View logs' })).toHaveAttribute('href', '/logs?container=local_ai_server');
    expect(screen.getByRole('button', { name: 'Restart local AI server' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'LLM on CPU help' })).toBeNull();
    for (const name of ['Server', 'Hardware', 'Loaded models', 'Model storage']) expect(within(screen.getByRole('region', { name })).queryAllByRole('button')).toEqual([]);
    // Shared card titles and figures carry no help glyph (R3).
    for (const label of ['About Server', 'About Hardware', 'About Loaded models', 'About Model storage', 'CPU help', 'RAM help', 'STT help']) {
        expect(screen.queryByRole('button', { name: label })).toBeNull();
    }
});

it('restart confirm shows calls in progress from the Docker overview', async () => {
    mockApi(2);
    mount();
    await screen.findByText('Local AI server reachable');
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/system/docker/overview', expect.anything()));
    fireEvent.click(screen.getByRole('button', { name: 'Restart local AI server' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/calls using local STT, LLM or TTS fail meanwhile/)).toBeVisible();
    expect(within(dialog).getByText('2')).toHaveClass('text-destructive');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(axios.post).not.toHaveBeenCalled();
});

it('syncs tabs and library sub-tabs with the URL', async () => {
    mockApi();
    mount();
    fireEvent.click(await screen.findByRole('tab', { name: 'Model library' }));
    expect(screen.getByTestId('search')).toHaveTextContent('tab=library');
    fireEvent.click(await screen.findByRole('tab', { name: /^TTS/ }));
    expect(screen.getByTestId('search')).toHaveTextContent('tab=library&type=tts');
    fireEvent.click(screen.getByRole('tab', { name: 'Community models' }));
    expect(screen.getByTestId('search')).toHaveTextContent('tab=community');
    expect(await screen.findByText('Add custom model')).toBeInTheDocument();
});

it('shows fit pills, recommended first, filters and delete disabled for the active model', async () => {
    mockApi();
    mount('/models?tab=library&type=stt');
    expect(await screen.findByText('Needs 4 GB RAM · 2.0 GB available')).toBeVisible();
    expect(screen.getAllByText('Fits · 40 MB').length).toBe(2);
    const items = within(screen.getByRole('region', { name: 'Model library' })).getAllByRole('listitem');
    expect(within(items[0]).getByText('Recommended')).toBeVisible();
    expect(within(items[0]).getByText('Faster')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Delete model vosk-small' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Download Whisper big' })).toBeEnabled();
    expect(screen.getByText(/^Recommended first · \d+ installed · /)).toBeVisible();
    for (const label of ['Recommended help', 'Quality help', 'Fit help']) expect(screen.queryByRole('button', { name: label })).toBeNull();
    for (const label of ['Help for Language', 'Help for Installed only', 'Help for Search']) {
        expect(screen.getByRole('button', { name: label })).toBeInTheDocument();
    }
    fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'fr-FR' } });
    expect(screen.queryByText('Whisper big')).toBeNull();
    expect(screen.getByText('Vosk French')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Language'), { target: { value: 'all' } });
    fireEvent.click(screen.getByLabelText('Installed only'));
    expect(screen.queryByText('Vosk French')).toBeNull();
    expect(screen.getByRole('button', { name: 'Vosk small' })).toBeVisible();
});

it('opens a details card on row click with the source link and licence line', async () => {
    mockApi();
    mount('/models?tab=library&type=stt');
    fireEvent.click(await screen.findByRole('button', { name: 'Vosk French' }));
    const card = screen.getByLabelText('Vosk French details');
    expect(within(card).getByRole('link', { name: /Source page/ })).toHaveAttribute('href', 'https://huggingface.co/a/b');
    expect(within(card).getByText('As stated on the source page')).toBeVisible();
    expect(within(card).queryByRole('button', { name: 'Source page help' })).toBeNull();
});

it('fills the download button with progress and turns it red on failure with reason and retry', async () => {
    downloads = [{ model_id: 'whisper-big', state: 'downloading', percent: 62, bytes_done: 1, bytes_total: 2, error: null, attempts: 1, started_at: null, finished_at: null }];
    mockApi();
    const view = mount('/models?tab=library&type=stt');
    expect(await screen.findByRole('button', { name: 'Downloading Whisper big 62%' })).toBeDisabled();
    expect(screen.getByText('62%')).toBeVisible();
    view.unmount();
    downloads = [{ model_id: 'whisper-big', state: 'failed', percent: 10, bytes_done: 1, bytes_total: 2,
        error: { reason: 'http_status', http_status: 404, message: 'HTTP Error 404' }, attempts: 2, started_at: null, finished_at: new Date().toISOString() }];
    mount('/models?tab=library&type=stt');
    const failed = await screen.findByRole('button', { name: 'Failed · why?' });
    expect(failed).toHaveClass('bg-destructive');
    expect(screen.queryByRole('button', { name: 'Failed download help' })).toBeNull();
    fireEvent.click(failed);
    const panel = screen.getByRole('alert');
    expect(within(panel).getByText('The source answered HTTP 404.')).toBeVisible();
    expect(within(panel).getByText(/Attempts: 2/)).toBeVisible();
    fireEvent.click(within(panel).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/wizard/local/download-model', expect.objectContaining({ model_id: 'whisper-big' })));
});

it('offers Play only on installed voices and enables it only for the active voice', async () => {
    mockApi();
    mount('/models?tab=library&type=tts');
    expect(await screen.findByRole('button', { name: 'Play sample of Lessac' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Play sample of Amy' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Play sample of Amy' })).toHaveAttribute('title', expect.stringContaining('Set active to preview'));
    expect(screen.queryByRole('button', { name: 'Play sample of Ryan' })).toBeNull();
});

it('local scope of the LLM form shows only local fields and writes the same keys', async () => {
    vi.mocked(axios.get).mockImplementation(async (url: string) => ({ data: url.endsWith('/env') ? { LOCAL_LLM_CHAT_FORMAT: 'chatml' }
        : url.endsWith('/yaml') ? { content: 'llm:\n  initial_greeting: Hello\nproviders:\n  local:\n    tool_call_policy: auto\n' } : {} }));
    vi.mocked(axios.post).mockResolvedValue({ data: {} });
    const { default: Actual } = await vi.importActual<{ default: typeof LLMPage }>('../Advanced/LLMPage');
    render(<MemoryRouter><Actual scope="local"/></MemoryRouter>);
    const policy = await screen.findByLabelText('Tool Policy Override');
    expect(screen.queryByLabelText('Initial Greeting')).toBeNull();
    expect(screen.getByLabelText('Chat Format')).toHaveValue('chatml');
    fireEvent.change(policy, { target: { value: 'strict' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/yaml', expect.objectContaining({ content: expect.stringContaining('tool_call_policy: strict') })));
    const yamlBody = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml')![1] as { content: string };
    expect(yamlBody.content).toContain('initial_greeting: Hello');
    expect(axios.post).toHaveBeenCalledWith('/api/config/env', expect.objectContaining({ LOCAL_LLM_CHAT_FORMAT: 'chatml' }));
});

it('previews the details card on hover after a short delay and on keyboard focus', async () => {
    mockApi();
    mount('/models?tab=library&type=stt');
    const name = await screen.findByRole('button', { name: 'Vosk French' });
    fireEvent.mouseEnter(name.closest('li')!);
    expect(screen.queryByLabelText('Vosk French details')).toBeNull();
    expect(await screen.findByLabelText('Vosk French details')).toBeVisible();
    fireEvent.mouseLeave(name.closest('li')!);
    expect(screen.queryByLabelText('Vosk French details')).toBeNull();
    fireEvent.focus(name);
    expect(screen.getByLabelText('Vosk French details')).toBeVisible();
    fireEvent.blur(name);
    expect(screen.queryByLabelText('Vosk French details')).toBeNull();
    expect(name).toHaveAttribute('aria-expanded', 'false');
});
