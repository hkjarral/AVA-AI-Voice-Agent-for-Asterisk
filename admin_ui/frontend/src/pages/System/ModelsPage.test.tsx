// @vitest-environment jsdom
import savedPayload from '../__payloads__/ModelsPage.json';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import ModelsPage from './ModelsPage';
import { clearActivity, getActivity } from '../../components/ui/notify';
import type { LiveStatusSnapshot } from '../../hooks/useLiveStatus';

// The status word lives in the Server card; load badges elsewhere may also read Unreachable (D96).
const serverCard = () => within(screen.getByRole('region', { name: 'Server' }));

vi.mock('axios');
// The local LLM form on the Runtime tab has its own tests.
vi.mock('../Advanced/LLMPage', () => ({ default: () => null }));

const liveStatusState = vi.hoisted(() => ({
    current: {
        snapshot: null as LiveStatusSnapshot | null,
        loading: false,
        connected: true,
        mode: 'stream' as const,
        error: null,
    },
}));

vi.mock('../../hooks/useLiveStatus', () => ({
    useLiveStatus: () => liveStatusState.current,
}));

const confirmMock = vi.hoisted(() => vi.fn().mockResolvedValue(false));
vi.mock('../../hooks/useConfirmDialog', () => ({
    useConfirmDialog: () => ({ confirm: confirmMock }),
}));

const localAIComponent = {
    state: 'degraded',
    freshness: 'fresh',
    summary: 'Local AI degraded, 0/3 models loaded',
    source: 'push',
    updated_at: '2026-06-27T05:31:21Z',
    details: {
        config: {
            runtime_mode: 'minimal',
            degraded: true,
        },
        gpu: {
            runtime_detected: false,
            runtime_usable: false,
            error: 'NVIDIA runtime not available in container.',
        },
        models: {
            stt: {
                backend: 'vosk',
                path: '/app/models/stt/vosk-model-en-us-0.22',
                loaded: false,
                display: 'vosk-model-en-us-0.22',
            },
            llm: {
                path: '/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf',
                loaded: false,
                display: 'phi-3-mini-4k-instruct.Q4_K_M.gguf',
                config: { context: 768, max_tokens: 64 },
                prompt_fit: {},
                auto_context: {},
                tool_capability: { level: 'none' },
            },
            tts: {
                backend: 'piper',
                path: '/app/models/tts/en_US-lessac-medium.onnx',
                loaded: false,
                display: 'en_US-lessac-medium.onnx',
            },
        },
    },
    metrics: { models_loaded: 0, models_total: 3 },
    warnings: [
        'stt: STT model not found at /app/models/stt/vosk-model-en-us-0.22',
        'tts: TTS model not found at /app/models/tts/en_US-lessac-medium.onnx',
    ],
    errors: [],
};

const liveStatusSnapshot = (): LiveStatusSnapshot => ({
    version: 1,
    event_id: 7,
    generated_at: new Date().toISOString(),
    summary: { state: 'degraded', component_count: 1 },
    components: {
        local_ai_server: localAIComponent,
    },
    local_ai_server: localAIComponent,
});

const installedModelsPayload = {
    stt: {
        vosk: [{ name: 'vosk-model-en-us-0.22', path: '/app/models/stt/vosk-model-en-us-0.22', size_mb: 0 }],
    },
    tts: {
        piper: [{ name: 'en_US-lessac-medium.onnx', path: '/app/models/tts/en_US-lessac-medium.onnx', size_mb: 0 }],
    },
    llm: [
        { name: 'phi-3-mini', path: '/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf', size_mb: 0 },
    ],
};

const mockModelsPageApis = (healthStatus = 'error', environment: Record<string, string | { set: boolean }> = {}, modelsPayload: unknown = installedModelsPayload) => {
    vi.mocked(axios.get).mockImplementation((url) => {
        if (url === '/api/wizard/local/available-models') {
            return Promise.resolve({
                data: {
                    catalog: { stt: [], tts: [], llm: [] },
                    language_names: {},
                    region_names: {},
                },
            });
        }
        if (url === '/api/system/live-status') {
            return Promise.resolve({ data: liveStatusState.current.snapshot || liveStatusSnapshot() });
        }
        if (url === '/api/system/health') {
            return Promise.resolve({
                data: {
                    local_ai_server: {
                        status: healthStatus,
                        details: healthStatus === 'connected' ? localAIComponent.details : { error: 'old health path timed out' },
                    },
                },
            });
        }
        if (url === '/api/local-ai/models') {
            return Promise.resolve({ data: modelsPayload });
        }
        if (url === '/api/local-ai/capabilities') {
            return Promise.resolve({ data: { stt: {}, tts: {} } });
        }
        if (url === '/api/config/env') {
            return Promise.resolve({ data: environment });
        }
        if (url === '/api/custom-models') {
            return Promise.resolve({ data: { enabled: false, models: [] } });
        }
        return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });
};

describe('ModelsPage Local AI status', () => {
    afterEach(() => {
        liveStatusState.current.snapshot = null;
        liveStatusState.current.loading = false;
        vi.clearAllMocks();
    });

    it('shows degraded pushed Local AI status as reachable instead of unreachable', async () => {
        liveStatusState.current.snapshot = liveStatusSnapshot();
        mockModelsPageApis();

        render(
            <MemoryRouter>
                <ModelsPage />
            </MemoryRouter>
        );

        await waitFor(() => expect(screen.getByText('Degraded')).toBeInTheDocument());

        expect(screen.getByText(/Local AI Server is reachable but degraded/i)).toBeInTheDocument();
        expect(screen.queryByText(/Local AI Server is not reachable/i)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /^Start Local AI Server/i })).not.toBeInTheDocument();
        expect(screen.getAllByText('vosk-model-en-us-0.22').length).toBeGreaterThan(0);
        expect(screen.getAllByText('en_US-lessac-medium.onnx').length).toBeGreaterThan(0);
    });

    it('shows the pipeline LLM and its limits instead of a warning when minimal mode leaves the built-in LLM unloaded', async () => {
        const loaded = { ...localAIComponent.details.models, stt: { ...localAIComponent.details.models.stt, loaded: true }, tts: { ...localAIComponent.details.models.tts, loaded: true } };
        const pipeline_llm = { pipeline: 'local_hybrid', provider: 'native_llm', type: 'openai', local: false, model: 'big-model', max_tokens: 200, context: null, builtin_llm_needed: false, usage_valid_for_ms: 250 };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: {
            ...localAIComponent, state: 'ready', warnings: [], details: { ...localAIComponent.details, runtime_mode: 'minimal', config: { runtime_mode: 'minimal' }, models: loaded, pipeline_llm },
        } } };
        mockModelsPageApis();
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);

        await waitFor(() => expect(screen.getByText(/Saved configuration:/)).toHaveTextContent('Saved configuration: native_llm LLM of pipeline local_hybrid: big-model · max 200 tokens · context is set on the LLM server. Saved configuration; active engine settings are not verified.'));
        expect(screen.getAllByText('Not used').length).toBeGreaterThan(0);
        expect(screen.queryByText(/Local AI Server is reachable but degraded/i)).not.toBeInTheDocument();
        expect(screen.queryByText(/LOCAL_AI_MODE=full/)).not.toBeInTheDocument();
        const requests = vi.mocked(axios.get).mock.calls.length;
        await waitFor(() => expect(screen.queryAllByText('Not used')).toHaveLength(0));
        expect(vi.mocked(axios.get).mock.calls.length).toBe(requests);
    });

    it('keeps the normal LLM state and advice when another enabled pipeline needs the built-in LLM', async () => {
        const pipeline_llm = { pipeline: 'local_hybrid', provider: 'native_llm', type: 'openai', local: false, model: 'big-model', max_tokens: 200, builtin_llm_needed: true };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: {
            ...localAIComponent, details: { ...localAIComponent.details, runtime_mode: 'minimal', pipeline_llm },
        } } };
        mockModelsPageApis();
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);

        await waitFor(() => expect(screen.getByText('LOCAL_AI_MODE=full')).toBeInTheDocument());
        expect(screen.queryByText('Not used')).not.toBeInTheDocument();
        expect(screen.queryByText(/Saved configuration:/)).not.toBeInTheDocument();
    });

    it('keeps the minimal-mode LLM advice when no pipeline LLM replaces the built-in one', async () => {
        liveStatusState.current.snapshot = liveStatusSnapshot();
        mockModelsPageApis();
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);

        await waitFor(() => expect(screen.getByText('LOCAL_AI_MODE=full')).toBeInTheDocument());
        expect(screen.queryByText('Not used')).not.toBeInTheDocument();
    });

    it.each(['stale', 'expired'])('uses current health instead of a %s failure, including stream updates', async (freshness) => {
        const failed = { ...localAIComponent, state: 'unreachable', freshness };
        liveStatusState.current.snapshot = {
            ...liveStatusSnapshot(),
            components: { local_ai_server: failed },
        };
        mockModelsPageApis('connected');
        const view = render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        await waitFor(() => expect(screen.getByText('Reachable')).toBeInTheDocument());

        liveStatusState.current.snapshot = {
            ...liveStatusSnapshot(), event_id: 8,
            components: { local_ai_server: { ...failed, updated_at: '2026-06-27T05:31:23Z' } },
        };
        view.rerender(<MemoryRouter><ModelsPage /></MemoryRouter>);
        await waitFor(() => expect(screen.getByText('Reachable')).toBeInTheDocument());
        expect(screen.queryByText(/Local AI Server is not reachable/i)).not.toBeInTheDocument();

        // A new, fresh failure must still be shown; recovery is not sticky.
        liveStatusState.current.snapshot = {
            ...liveStatusSnapshot(), event_id: 9,
            components: { local_ai_server: { ...failed, freshness: 'fresh', updated_at: '2026-06-27T05:31:24Z' } },
        };
        view.rerender(<MemoryRouter><ModelsPage /></MemoryRouter>);
        await waitFor(() => expect(serverCard().getByText('Unreachable')).toBeInTheDocument());
    });

    it('does not hide a current outage behind stale ready status', async () => {
        liveStatusState.current.snapshot = {
            ...liveStatusSnapshot(),
            components: { local_ai_server: { ...localAIComponent, state: 'ready', freshness: 'stale' } },
        };
        mockModelsPageApis('error');
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        await waitFor(() => expect(serverCard().getByText('Unreachable')).toBeInTheDocument());
    });

    it('falls back to legacy health status when pushed Local AI state is unknown', async () => {
        liveStatusState.current.snapshot = {
            ...liveStatusSnapshot(),
            components: {
                local_ai_server: {
                    ...localAIComponent,
                    state: 'unknown',
                    summary: 'Local AI status pending',
                },
            },
        };
        mockModelsPageApis();

        render(
            <MemoryRouter>
                <ModelsPage />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(vi.mocked(axios.get)).toHaveBeenCalledWith('/api/system/health', expect.objectContaining({ signal: expect.any(AbortSignal) }));
        });
        await waitFor(() => expect(serverCard().getByText('Unreachable')).toBeInTheDocument());
        expect(screen.getByText(/Local AI Server is not reachable/i)).toBeInTheDocument();
    });
    it.each(['/app/models/stt/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17', '/models/custom-b'])('retains and applies explicit SenseVoice settings at %s after a failure', async path => {
        const component = {
            ...localAIComponent, state: 'ready',
            details: { ...localAIComponent.details, config: { runtime_mode: 'full' },
                models: { ...localAIComponent.details.models, stt: {
                    backend: 'sherpa', loaded: true, path: '/models/loaded-sense-voice', sherpa_model_type: 'offline',
                    sherpa_model_family: 'sense_voice', sherpa_sense_voice_language: 'auto',
                    sherpa_sense_voice_use_itn: true,
                } },
            },
        };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: component } };
        mockModelsPageApis('connected', {}, { ...installedModelsPayload, stt: { sherpa: [{ name: 'Target SenseVoice', path, size_mb: 155 }] } });
        vi.mocked(axios.post)
            .mockResolvedValueOnce({ data: { success: false, message: 'Recognizer verification failed' } })
            .mockResolvedValueOnce({ data: { success: true } });
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const target = await screen.findByRole('option', { name: 'Target SenseVoice' });
        fireEvent.change(target.closest('select')!, { target: { value: `sherpa:${path}` } });
        const language = await screen.findByLabelText('SenseVoice Language');
        fireEvent.change(language, { target: { value: 'zh' } });
        fireEvent.change(screen.getByLabelText('Punctuation (ITN)'), { target: { value: 'false' } });
        fireEvent.click(screen.getByRole('button', { name: /Apply Changes/i }));
        await screen.findAllByText(/Recognizer verification failed/);
        expect(language).toHaveValue('zh');
        expect(screen.getByLabelText('Punctuation (ITN)')).toHaveValue('false');
        fireEvent.click(screen.getByRole('button', { name: /Apply Changes/i }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(2));
        for (const [, payload] of vi.mocked(axios.post).mock.calls) {
            expect(payload).toMatchObject({ sherpa_sense_voice_language: 'zh', sherpa_sense_voice_use_itn: false });
        }
    });

    it.each(['small.en', 'small'])('shows the running Faster Whisper model %s in the STT menu', async path => {
        const component = { ...localAIComponent, details: { ...localAIComponent.details,
            models: { ...localAIComponent.details.models, stt: { backend: 'faster_whisper', loaded: true, path } } } };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: component } };
        mockModelsPageApis('connected');
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const menu = (await screen.findByRole('option', { name: 'Whisper Medium' })).closest('select')!;
        expect(menu).toHaveValue(`faster_whisper:${path}`);
        expect(menu.querySelectorAll(`option[value="faster_whisper:${path}"]`)).toHaveLength(1);
    });

    it('keeps a pending Faster Whisper model selected when live status changes', async () => {
        const updateModel = (path: string, event_id: number) => {
            const component = { ...localAIComponent, details: { ...localAIComponent.details,
                models: { ...localAIComponent.details.models, stt: { backend: 'faster_whisper', loaded: true, path } } } };
            liveStatusState.current.snapshot = { ...liveStatusSnapshot(), event_id, components: { local_ai_server: component } };
        };
        updateModel('small.en', 7);
        mockModelsPageApis('connected');
        const view = render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const menu = (await screen.findByRole('option', { name: 'Whisper Medium' })).closest('select')!;
        fireEvent.change(menu, { target: { value: 'faster_whisper:medium' } });
        fireEvent.change(menu, { target: { value: 'faster_whisper:small.en' } });
        updateModel('large-v3', 8);
        view.rerender(<MemoryRouter><ModelsPage /></MemoryRouter>);
        expect(await within(menu).findByRole('option', { name: 'Whisper large-v3' })).toBeVisible();
        expect(menu).toHaveValue('faster_whisper:small.en');
        fireEvent.change(menu, { target: { value: 'faster_whisper:large-v3' } });
        expect(within(menu).queryByRole('option', { name: 'Whisper small.en' })).toBeNull();
        expect(within(menu).getAllByRole('option', { name: 'Whisper large-v3' })).toHaveLength(1);
    });

    it.each([false, true])('updates only a noncredential chat format on model switch (protected=%s)', async protectedFormat => {
        const component = { ...localAIComponent, state: 'ready', details: {
            ...localAIComponent.details, config: { runtime_mode: 'full' },
        } };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: component } };
        const path = '/app/models/llm/test.gguf';
        mockModelsPageApis('connected', { OPENAI_API_KEY: { set: true }, LOCAL_LLM_CHAT_FORMAT: protectedFormat ? { set: true } : 'legacy' }, {
            ...installedModelsPayload, llm: [...installedModelsPayload.llm, { name: 'Test model', path, chat_format: 'chatml' }],
        });
        vi.mocked(axios.post).mockResolvedValue({ data: { success: true } });
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const option = await screen.findByRole('option', { name: 'Test model' });
        fireEvent.change(option.closest('select')!, { target: { value: path } });
        fireEvent.click(screen.getByRole('button', { name: /Apply Changes/i }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/local-ai/switch', expect.objectContaining({ model_path: path })));
        const envWrites = vi.mocked(axios.post).mock.calls.filter(([url]) => url === '/api/config/env');
        expect(envWrites.map(([, body]) => body)).toEqual(protectedFormat ? [] : [{ LOCAL_LLM_CHAT_FORMAT: 'chatml' }]);
    });

    it('reports a failed apply as a recorded error toast instead of a page-level banner', async () => {
        clearActivity();
        const component = { ...localAIComponent, state: 'ready', details: { ...localAIComponent.details, config: { runtime_mode: 'full' } } };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: component } };
        const path = '/app/models/llm/apply-failure.gguf';
        mockModelsPageApis('connected', {}, { ...installedModelsPayload, llm: [...installedModelsPayload.llm, { name: 'Apply failure model', path }] });
        vi.mocked(axios.post).mockRejectedValue({ message: 'fixture offline' });
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const option = await screen.findByRole('option', { name: 'Apply failure model' });
        fireEvent.change(option.closest('select')!, { target: { value: path } });
        fireEvent.click(screen.getByRole('button', { name: /Apply Changes/i }));
        const message = await screen.findByText(/^Failed to apply changes/);
        expect(message.closest('[role="alert"]')).toHaveAttribute('aria-live', 'assertive');
        expect(getActivity().entries[0]).toMatchObject({ kind: 'error' });
        expect(getActivity().entries[0].message).toMatch(/^Failed to apply changes/);
    });

    it.each(['recovered','failed','unavailable'])('shows safe model-switch recovery guidance for %s without offering the failed forward operation', async recovery_status => {
        const component = { ...localAIComponent, state:'ready', details:{ ...localAIComponent.details, config:{runtime_mode:'full'} } };
        liveStatusState.current.snapshot={...liveStatusSnapshot(),components:{local_ai_server:component}};
        const path='/app/models/llm/invented-switch.gguf';
        mockModelsPageApis('connected',{}, {...installedModelsPayload,llm:[...installedModelsPayload.llm,{name:'Invented switch model',path}]});
        const data={status:'warning',success:false,recovery_status,service_available:recovery_status==='recovered',health_status:'not_checked',message:'The replacement was not ready.',settings_pending:null,remediation:'AVA attempted to undo this model change. Verify saved settings before restarting.',inspection_command:'safe bound inspection',host_command:'unsafe forward recreate'};
        vi.mocked(axios.post).mockResolvedValue({status:200,data});
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const option=await screen.findByRole('option',{name:'Invented switch model'});
        fireEvent.change(option.closest('select')!,{target:{value:path}});
        fireEvent.click(screen.getByRole('button',{name:/Apply Changes/i}));
        await waitFor(()=>expect(screen.getAllByText(/safe bound inspection/).length).toBeGreaterThan(0));
        expect(screen.queryByText(/unsafe forward recreate/)).not.toBeInTheDocument();
        expect(screen.queryByText('Model switch requested. Server will restart.')).not.toBeInTheDocument();
    });

    it('shows persisted SenseVoice settings while another backend is active and sends exactly those values', async () => {
        const path = '/app/models/stt/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17';
        const component = { ...localAIComponent, state: 'ready', details: {
            ...localAIComponent.details, config: { runtime_mode: 'full' },
        } };
        liveStatusState.current.snapshot = { ...liveStatusSnapshot(), components: { local_ai_server: component } };
        mockModelsPageApis('connected', { SHERPA_SENSE_VOICE_LANGUAGE: 'zh', SHERPA_SENSE_VOICE_USE_ITN: ' OFF ' }, {
            ...installedModelsPayload, stt: { ...installedModelsPayload.stt, sherpa: [{ name: 'SenseVoice', path, size_mb: 155 }] },
        });
        vi.mocked(axios.post).mockResolvedValue({ data: { success: true } });
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        const option = await screen.findByRole('option', { name: 'SenseVoice' });
        fireEvent.change(option.closest('select')!, { target: { value: `sherpa:${path}` } });
        expect(await screen.findByLabelText('SenseVoice Language')).toHaveValue('zh');
        expect(screen.getByLabelText('Punctuation (ITN)')).toHaveValue('false');
        fireEvent.click(screen.getByRole('button', { name: /Apply Changes/i }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/local-ai/switch', expect.objectContaining({
            sherpa_sense_voice_language: 'zh', sherpa_sense_voice_use_itn: false,
        })));
        expect({ endpoint:'/api/local-ai/switch', body:vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/local-ai/switch')![1] }).toEqual(savedPayload);
    });

    it.each([[3, true], [null, false]])('states %s calls in progress in the Delete model confirm', async (calls, known) => {
        mockModelsPageApis('connected', {}, { ...installedModelsPayload, stt: { vosk: [...installedModelsPayload.stt.vosk, { name: 'spare-stt', path: '/app/models/stt/spare-stt', size_mb: 0 }] } });
        const baseGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config) => url === '/api/system/docker/overview'
            ? Promise.resolve({ data: { containers: [], host: {}, calls_in_progress: 3, calls_in_progress_known: known } })
            : baseGet(url, config));
        render(<MemoryRouter><ModelsPage /></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/system/docker/overview', expect.anything()));
        fireEvent.click(await screen.findByRole('tab', { name: 'Model library' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Delete model spare-stt' }));
        await waitFor(() => expect(confirmMock).toHaveBeenCalledWith(expect.objectContaining({
            title: 'Delete Model?', impact: expect.objectContaining({ callsInProgress: calls }),
        })));
    });

    it.each(['stale', 'expired'])('does not renew usage proof through %s status and health fallback', async freshness => {
        const details={...localAIComponent.details,runtime_mode:'minimal',pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,builtin_llm_needed:false,usage_valid_for_ms:30000}};
        liveStatusState.current.snapshot={...liveStatusSnapshot(),components:{local_ai_server:{...localAIComponent,freshness,details}}};
        mockModelsPageApis('connected');
        const baseGet=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config)=>url==='/api/system/health'?Promise.resolve({data:{local_ai_server:{status:'connected',details}}}):baseGet(url,config));
        render(<MemoryRouter><ModelsPage/></MemoryRouter>);
        await waitFor(()=>expect(serverCard().getByText('Reachable')).toBeInTheDocument());
        expect(screen.queryByText(/Saved configuration:/)).not.toBeInTheDocument();
        expect(screen.queryAllByText('Not used')).toHaveLength(0);
    });

    it('does not reinstate an older hook proof after HTTP, and accepts a new backend epoch',async()=>{
        const proof={...localAIComponent.details,runtime_mode:'minimal',pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,builtin_llm_needed:false,usage_valid_for_ms:30000}};
        const old={...liveStatusSnapshot(),generated_at:new Date(Date.now()-1000).toISOString(),event_id:100,observed_at_monotonic_ms:performance.now()-1000,components:{local_ai_server:{...localAIComponent,state:'ready',details:proof}}};
        liveStatusState.current.snapshot=old;
        mockModelsPageApis('connected');
        const baseGet=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url,config)=>url==='/api/system/live-status'?Promise.resolve({data:{...liveStatusSnapshot(),event_id:1,components:{local_ai_server:{...localAIComponent,state:'ready',details:{...proof,pipeline_llm:null}}}}}):baseGet(url,config));
        const view=render(<MemoryRouter><ModelsPage/></MemoryRouter>);
        await waitFor(()=>expect(serverCard().getByText('Reachable')).toBeInTheDocument());
        liveStatusState.current.snapshot={...old,components:{...old.components,local_ai_server:{...old.components.local_ai_server,details:{...proof,pipeline_llm:{...proof.pipeline_llm,usage_valid_for_ms:29000}}}}};
        view.rerender(<MemoryRouter><ModelsPage/></MemoryRouter>);
        expect(screen.queryAllByText('Not used')).toHaveLength(0);
        const reads = () => vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/system/health').length;
        const before = reads();
        liveStatusState.current.snapshot = {...old, components: {local_ai_server: {...old.components.local_ai_server, freshness: 'stale'}}};
        view.rerender(<MemoryRouter><ModelsPage/></MemoryRouter>);
        await waitFor(() => expect(reads()).toBeGreaterThan(before));
        expect(screen.queryAllByText('Not used')).toHaveLength(0);
        liveStatusState.current.snapshot={...old,event_id:0,generated_at:new Date(Date.now()+1000).toISOString(),observed_at_monotonic_ms:performance.now()};
        view.rerender(<MemoryRouter><ModelsPage/></MemoryRouter>);
        await waitFor(()=>expect(screen.getAllByText('Not used').length).toBeGreaterThan(0));
    });

});
