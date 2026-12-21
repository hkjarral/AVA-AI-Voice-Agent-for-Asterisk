import {ProviderFormSection} from './ProviderSettingsSections';
import { InheritedField } from '@/components/config/SetPerAgentNotice';
import { ProviderCredentialGuide } from './ProviderCredentialGuide';
import { Field, Select, TextArea, TextInput, Toggle } from '@/components/ui';
import React, { useState, useEffect, useCallback, useRef } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { AlertCircle, RefreshCw } from 'lucide-react';
import { localAIStatusFromLiveSnapshot, savedPipelineLLM, pipelineLLMLimits, useExpiringPipelineLLM } from '../../../utils/liveStatus';
import { KOKORO_LANGUAGE_OPTIONS, KOKORO_VOICES } from '../../../config/kokoroVoices';

interface LocalProviderFormProps {
    config: any;
    onChange: (newConfig: any) => void;
    /** Unused here; accepted for prop-shape parity with full-agent forms. */
    providerKey?: string;
}

const LocalProviderForm: React.FC<LocalProviderFormProps> = ({ config, onChange }) => {
    // Store raw data for backend discovery
    const [rawModelData, setRawModelData] = useState<any>({ stt: {}, tts: {}, llm: [] });
    // Flattened catalog for easy model lookup
    const [modelCatalog, setModelCatalog] = useState<any>({ stt: [], llm: [], tts: [] });
    const [loading, setLoading] = useState(true);
    const [fetchError, setFetchError] = useState<string | null>(null);

    // Current status from Local AI Server
    const [currentStatus, setCurrentStatus] = useState<any>(null);
    const [statusLoading, setStatusLoading] = useState(true);
    const statusRequest = useRef(0);
    const statusPending = useRef(false);
    const installedKokoroVoices = Object.keys(modelCatalog.tts.find((model: any) => model.id === 'kokoro_82m')?.voice_files || {});
    const kokoroVoices = installedKokoroVoices.length ? installedKokoroVoices : KOKORO_VOICES.map(voice => voice.id);
    const kokoroDisplayedVoice = currentStatus?.kokoro?.voice || config.kokoro_voice || 'af_heart';
    const kokoroDisplayedLanguage = currentStatus?.kokoro?.lang || config.kokoro_lang || 'a';

    useEffect(() => {
        const fetchModels = async () => {
            try {
                // Fetch installed models from local_ai API
                const res = await axios.get('/api/local-ai/models');
                const data = res.data;
                setRawModelData(data);

                // Flatten STT models (Dict[backend, List[Model]]) -> List[Model]
                const sttModels = Object.values(data.stt || {}).flat();

                // Flatten TTS models (Dict[backend, List[Model]])
                const ttsModels = Object.values(data.tts || {}).flat();

                setModelCatalog({
                    stt: sttModels,
                    llm: data.llm || [],
                    tts: ttsModels
                });
            } catch (err) {
                console.error("Failed to fetch local models", err);
                setFetchError("Could not load installed models. Ensure AI Engine is running.");
            } finally {
                setLoading(false);
            }
        };

        fetchModels();
    }, []);

    const fetchCurrentStatus = useCallback(async () => {
        const owner = ++statusRequest.current;
        statusPending.current = true;
        const started = performance.now();
        setStatusLoading(true);
        try {
            const [liveStatusRes, healthRes] = await Promise.allSettled([
                axios.get('/api/system/live-status', {timeout: 30000}),
                axios.get('/api/system/health', {timeout: 30000}),
            ]);
            if (owner !== statusRequest.current) return;
            if (liveStatusRes.status === 'fulfilled') {
                const liveLocalAI = localAIStatusFromLiveSnapshot(liveStatusRes.value.data, performance.now() - started);
                if (liveLocalAI?.connected) {
                    setCurrentStatus(liveLocalAI.details);
                    return;
                }
            }
            if (healthRes.status === 'fulfilled' && healthRes.value.data?.local_ai_server?.status === 'connected') {
                setCurrentStatus({...healthRes.value.data.local_ai_server.details, pipeline_llm: null});
            } else {
                setCurrentStatus(null);
            }
        } catch (err) {
            if (owner !== statusRequest.current) return;
            setCurrentStatus(null);
            console.error("Failed to fetch current status", err);
        } finally {
            if (owner === statusRequest.current) {
                statusPending.current = false;
                setStatusLoading(false);
            }
        }
    }, []);

    // Fetch status on mount and every 15s to stay fresh
    useEffect(() => {
        fetchCurrentStatus();
        const interval = setInterval(() => {
            if (!statusPending.current) void fetchCurrentStatus();
        }, 15000);
        return () => { ++statusRequest.current; clearInterval(interval); };
    }, [fetchCurrentStatus]);

    const numericInputValue = (value: any, fallback: number) => {
        if (value === undefined || value === null || value === '') return fallback;
        if (typeof value === 'number') return Number.isFinite(value) ? value : fallback;
        if (typeof value === 'string') {
            const trimmed = value.trim();
            const direct = Number(trimmed);
            if (Number.isFinite(direct)) return trimmed;

            const envDefault = trimmed.match(/^\$\{[^}:]+(?::[-=]([^}]*))?\}$/)?.[1];
            if (envDefault !== undefined) {
                const resolved = Number(envDefault);
                if (Number.isFinite(resolved)) return envDefault;
            }
        }
        return fallback;
    };

    const handleChange = (field: string, value: any) => {
        // If changing model backend, also try to set a sane default model path if available
        if (field === 'stt_backend') {
            // Logic to auto-select recommended model could go here, but for now just change backend
        }
        onChange({ ...config, [field]: value });
    };

    const name = (config?.name || '').toLowerCase();
    const caps = config?.capabilities || [];
    const pipelineLLM = useExpiringPipelineLLM(savedPipelineLLM(currentStatus));
    const isFullAgent = (caps.includes('stt') && caps.includes('llm') && caps.includes('tts'));

    // For modular providers, detect role by name or capability
    const isSTT = isFullAgent || name.includes('stt') || caps.includes('stt');
    const isTTS = isFullAgent || name.includes('tts') || caps.includes('tts');
    const isLLM = isFullAgent || name.includes('llm') || caps.includes('llm') || (!name.includes('stt') && !name.includes('tts'));

    // Helpers to find model details
    const getModelPathPlaceholder = (backend: string, _type: 'stt' | 'tts') => {
        if (loading) return "Loading...";
        if (backend === 'vosk') return '/app/models/stt/vosk-model-en-us-0.22';
        if (backend === 'sherpa') {
            return config.sherpa_model_type === 'offline'
                ? '/app/models/stt/sherpa-onnx-zipformer-en-2023-06-26'
                : '/app/models/stt/sherpa-onnx-streaming-zipformer-en-2023-06-26';
        }
        if (backend === 'tone') return '/app/models/stt/t-one';
        if (backend === 'piper') return '/app/models/tts/en_US-lessac-medium.onnx';
        if (backend === 'kokoro') return '/app/models/tts/kokoro';
        return '';
    };

    return (
        <div className="space-y-6">
            {/* Full Agent Notice */}
            {isFullAgent && (
                <ProviderFormSection tab="models"><div className="bg-green-50/50 dark:bg-green-900/10 p-3 rounded-md border border-green-200 dark:border-green-900/30 text-sm text-green-800 dark:text-green-300">
                    <strong>Full Agent Mode:</strong> This provider handles STT, LLM, and TTS together via Local AI Server.
                </div></ProviderFormSection>
            )}

            {/* Currently Loaded Models - Live Status */}
            {currentStatus && (
                <ProviderFormSection tab="models"><div className="bg-blue-50/50 dark:bg-blue-900/10 p-4 rounded-md border border-blue-200 dark:border-blue-900/30">
                    <div className="flex items-center justify-between mb-3">
                        <h4 className="font-semibold text-sm text-blue-800 dark:text-blue-300">📊 Currently Loaded</h4>
                        <button
                            type="button"
                            onClick={fetchCurrentStatus}
                            className="p-1 rounded hover:bg-blue-100 dark:hover:bg-blue-800/30 transition-colors"
                            title="Refresh status"
                        >
                            <RefreshCw className={`w-3.5 h-3.5 text-blue-600 dark:text-blue-400 ${statusLoading ? 'animate-spin' : ''}`} />
                        </button>
                    </div>
                    {(!!currentStatus?.config?.degraded || !!currentStatus?.config?.mock_models) && (
                        <div className="mb-3 space-y-2">
                            {!!currentStatus?.config?.mock_models && (
                                <div className="p-2 bg-blue-500/10 border border-blue-500/30 rounded text-xs text-blue-700 dark:text-blue-300 flex items-start gap-2">
                                    <AlertCircle className="w-4 h-4 mt-0.5 flex-shrink-0" />
                                    <div>
                                        <div className="font-medium">Mock models enabled</div>
                                        <div className="opacity-80">`LOCAL_AI_MOCK_MODELS=1` is set; status may not reflect real model loading.</div>
                                    </div>
                                </div>
                            )}

                            {!!currentStatus?.config?.degraded && (
                                <div className="p-2 bg-yellow-500/10 border border-yellow-500/30 rounded text-xs text-yellow-700 dark:text-yellow-300">
                                    <div className="flex items-start gap-2">
                                        <AlertCircle className="w-4 h-4 mt-0.5 flex-shrink-0" />
                                        <div>
                                            <div className="font-medium">Degraded mode</div>
                                            <div className="opacity-80">Some components failed to initialize on startup.</div>
                                        </div>
                                    </div>
                                    {currentStatus?.config?.startup_errors && Object.keys(currentStatus.config.startup_errors).length > 0 && (
                                        <details className="mt-2">
                                            <summary className="cursor-pointer opacity-90">
                                                Startup errors ({Object.keys(currentStatus.config.startup_errors).length})
                                            </summary>
                                            <ul className="mt-2 space-y-1 opacity-90">
                                                {Object.entries(currentStatus.config.startup_errors).map(([k, v]: any) => (
                                                    <li key={k} className="flex gap-2">
                                                        <span className="font-mono">{k}:</span>
                                                        <span className="break-words">{String(v)}</span>
                                                    </li>
                                                ))}
                                            </ul>
                                        </details>
                                    )}
                                </div>
                            )}
                        </div>
                    )}
                    <div className="space-y-0 divide-y divide-blue-200/50 dark:divide-blue-800/30">
                        {/* STT Status */}
                        <div className="py-2.5 first:pt-0">
                            <div className="flex items-center gap-2">
                                <span className="text-[10px] uppercase tracking-wider text-muted-foreground w-8 flex-shrink-0">STT</span>
                                {currentStatus.models?.stt?.loaded ? (
                                    <span className="w-1.5 h-1.5 rounded-full bg-green-500 flex-shrink-0"></span>
                                ) : (
                                    <span className="w-1.5 h-1.5 rounded-full bg-yellow-500 flex-shrink-0"></span>
                                )}
                                <span className="text-sm font-medium">
                                    {currentStatus.stt_backend?.charAt(0).toUpperCase() + currentStatus.stt_backend?.slice(1) || 'Unknown'}
                                </span>
                                {currentStatus.kroko_embedded && (
                                    <span className="text-[10px] px-1.5 py-0.5 bg-purple-100 dark:bg-purple-900/30 text-purple-600 rounded-full">
                                        Embedded:{currentStatus.kroko_port || 6006}
                                    </span>
                                )}
                                {currentStatus.stt_backend === 'kroko' && !currentStatus.kroko_embedded && (
                                    <span className="text-[10px] px-1.5 py-0.5 bg-blue-100 dark:bg-blue-900/30 text-blue-600 rounded-full">Cloud</span>
                                )}
                            </div>
                            {currentStatus.models?.stt?.path && (
                                <div className="ml-8 text-xs text-muted-foreground truncate" title={currentStatus.models.stt.path}>
                                    {currentStatus.models.stt.path}
                                </div>
                            )}
                        </div>

                        {/* Saved default-pipeline LLM configuration in minimal mode */}
                        {pipelineLLM ? (
                        <div className="py-2.5">
                            <div className="flex items-center gap-2">
                                <span className="text-[10px] uppercase tracking-wider text-muted-foreground w-8 flex-shrink-0">LLM</span>
                                <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 bg-muted-foreground`}></span>
                                <span className="text-sm font-medium truncate">{pipelineLLM.provider}</span>
                                <span className="text-[10px] px-1.5 py-0.5 bg-blue-100 dark:bg-blue-900/30 text-blue-600 rounded-full">Pipeline: {pipelineLLM.pipeline}</span>
                            </div>
                            <div className="ml-8 text-xs text-muted-foreground mt-0.5 truncate">{pipelineLLMLimits(pipelineLLM)}</div>
                            <div className="ml-8 text-xs text-muted-foreground truncate">Saved configuration; active engine settings are not verified · built-in LLM not used (minimal mode)</div>
                        </div>
                        ) : (
                        <div className="py-2.5">
                            <div className="flex items-center gap-2">
                                <span className="text-[10px] uppercase tracking-wider text-muted-foreground w-8 flex-shrink-0">LLM</span>
                                {currentStatus.models?.llm?.loaded ? (
                                    <span className="w-1.5 h-1.5 rounded-full bg-green-500 flex-shrink-0"></span>
                                ) : (
                                    <span className="w-1.5 h-1.5 rounded-full bg-yellow-500 flex-shrink-0"></span>
                                )}
                                <span className="text-sm font-medium truncate">
                                    {currentStatus.models?.llm?.path?.split('/').pop() || 'Not loaded'}
                                </span>
                            </div>
                            <div className="ml-8 flex items-center gap-3 text-xs text-muted-foreground mt-0.5">
                                <span>ctx: <span className="font-mono">{currentStatus.models?.llm?.config?.context || '—'}</span></span>
                                <span>threads: <span className="font-mono">{currentStatus.models?.llm?.config?.threads || '—'}</span></span>
                                {currentStatus.models?.llm?.config?.max_tokens && (
                                    <span>max_tok: <span className="font-mono">{currentStatus.models.llm.config.max_tokens}</span></span>
                                )}
                            </div>
                        </div>
                        )}

                        {/* TTS Status */}
                        <div className="py-2.5 last:pb-0">
                            <div className="flex items-center gap-2">
                                <span className="text-[10px] uppercase tracking-wider text-muted-foreground w-8 flex-shrink-0">TTS</span>
                                {currentStatus.models?.tts?.loaded ? (
                                    <span className="w-1.5 h-1.5 rounded-full bg-green-500 flex-shrink-0"></span>
                                ) : (
                                    <span className="w-1.5 h-1.5 rounded-full bg-yellow-500 flex-shrink-0"></span>
                                )}
                                <span className="text-sm font-medium">
                                    {currentStatus.tts_backend?.charAt(0).toUpperCase() + currentStatus.tts_backend?.slice(1) || 'Unknown'}
                                </span>
                                {currentStatus.kokoro_mode === 'local' && (
                                    <span className="text-[10px] px-1.5 py-0.5 bg-green-100 dark:bg-green-900/30 text-green-600 rounded-full">Local</span>
                                )}
                                {currentStatus.kokoro_mode === 'api' && (
                                    <span className="text-[10px] px-1.5 py-0.5 bg-blue-100 dark:bg-blue-900/30 text-blue-600 rounded-full">API</span>
                                )}
                            </div>
                            <div className="ml-8 text-xs text-muted-foreground">
                                {currentStatus.kokoro_voice ? `Voice: ${currentStatus.kokoro_voice}` : currentStatus.models?.tts?.path || 'Not configured'}
                            </div>
                        </div>
                    </div>
                </div></ProviderFormSection>
            )}
            {statusLoading && !currentStatus && (
                <ProviderFormSection tab="models"><div className="bg-muted/50 p-4 rounded-md animate-pulse">
                    <div className="h-4 bg-muted rounded w-1/3 mb-2"></div>
                    <div className="h-3 bg-muted rounded w-full"></div>
                </div></ProviderFormSection>
            )}

            {/* Error Banner */}
            {fetchError && (
                <ProviderFormSection tab="models"><div className="bg-red-50 dark:bg-red-900/10 p-3 rounded-md border border-red-200 dark:border-red-900/30 text-sm text-red-600 dark:text-red-400 flex items-center gap-2">
                    <AlertCircle className="w-4 h-4" />
                    {fetchError}
                </div></ProviderFormSection>
            )}

            {/* Greeting (for full agents) */}
            {isFullAgent && (
                <ProviderFormSection tab="models"><div>
                    <InheritedField name="greeting"><h4 className="font-semibold mb-3">Greeting</h4>
                    <div className="space-y-2">
                        <TextInput
                            type="text"
                            value={config.greeting || ''}
                            onChange={(e) => handleChange('greeting', e.target.value)}
                            placeholder="Hello! I'm your local AI assistant."
                        />
                        <p className="text-xs text-muted-foreground">
                            Initial greeting message spoken when a call starts.
                        </p>
                    </div>
                    </InheritedField>
                    <InheritedField name="instructions"><div className="space-y-2 mt-4">
                        <Field
                            label="Instructions (System Prompt)"
                            help={
                                <>
                                    <strong>System Prompt</strong> — instructions sent to the local LLM defining persona, tone, and behavior. Small local models (e.g. Qwen2.5 0.5B-1.5B) follow short, direct prompts best.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li>Keep it short — long prompts eat the context window</li>
                                        <li>Be explicit about response length ("answer in 1-2 sentences")</li>
                                        <li>Avoid complex reasoning — small models struggle with multi-step logic</li>
                                    </ul>
                                </>
                            }
                        >
                            <TextArea
                                className="min-h-[80px]"
                                value={config.instructions || ''}
                                onChange={(e) => handleChange('instructions', e.target.value)}
                                placeholder="You are a helpful voice assistant. Be concise and friendly."
                            />
                        </Field>
                        <p className="text-xs text-muted-foreground">
                            System prompt that defines the AI's behavior and personality.
                        </p>
                    </div></InheritedField>
                </div></ProviderFormSection>
            )}

            {/* Connection Settings */}
            <ProviderFormSection tab="connection"><div>
                <h4 className="font-semibold mb-3">Connection Settings</h4>
                <div className="space-y-2">
                    <Field
                        label={<>{isFullAgent ? 'Base URL / WebSocket URL' : 'WebSocket URL'}
                        <span className="text-xs text-muted-foreground ml-2">({isFullAgent ? 'base_url' : 'ws_url'})</span></>}
                        help={
                            <>
                                <strong>Local AI Server WebSocket URL</strong> — where ai_engine connects to the local STT/LLM/TTS stack.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li>Default: <code>ws://local_ai_server:8765</code> (Docker network)</li>
                                    <li>Use <code>ws://127.0.0.1:8765</code> if not in Docker</li>
                                    <li>The <code>${'${LOCAL_WS_URL:-...}'}</code> syntax pulls from env var with a fallback</li>
                                </ul>
                            </>
                        }
                    >
                        <TextInput
                            type="text"
                            value={isFullAgent
                                ? (config.base_url || '${LOCAL_WS_URL:-ws://local_ai_server:8765}')
                                : (config.ws_url || '${LOCAL_WS_URL:-ws://local_ai_server:8765}')}
                            onChange={(e) => handleChange(isFullAgent ? 'base_url' : 'ws_url', e.target.value)}
                            placeholder="${LOCAL_WS_URL:-ws://local_ai_server:8765}"
                        />
                    </Field>
                    <p className="text-xs text-muted-foreground">
                        WebSocket URL for local AI server. Change port if running on custom configuration.
                    </p>

                    <div className="space-y-2 mt-3">
                        <Field
                            label={<>Auth Token (optional)
                            <span className="text-xs text-muted-foreground ml-2">(auth_token)</span></>}
                            help={
                                <>
                                    <strong>Auth Token</strong> — optional shared secret between ai_engine and local_ai_server. Leave blank for unauthenticated localhost setups.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li>Set if local_ai_server is exposed beyond loopback</li>
                                        <li>Must match <code>LOCAL_WS_AUTH_TOKEN</code> env var in BOTH containers</li>
                                        <li>Stored as a password field — pulled from env at runtime</li>
                                    </ul>
                                </>
                            }
                        >
                            <TextInput
                                type="password"
                                value={config.auth_token || '${LOCAL_WS_AUTH_TOKEN:-}'}
                                onChange={(e) => handleChange('auth_token', e.target.value)}
                                placeholder="${LOCAL_WS_AUTH_TOKEN:-}"
                            />
                        </Field>
                        <p className="text-xs text-muted-foreground">
                            If set, local-ai-server requires an auth handshake; token must match `LOCAL_WS_AUTH_TOKEN` in both containers.
                        </p>
                    </div>
                </div>
            </div></ProviderFormSection>

            {/* Connection Parameters */}
            <div>
                <ProviderFormSection tab="connection"><h4 className="font-semibold mb-3">Connection Parameters</h4></ProviderFormSection>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <ProviderFormSection tab="advanced"><Field
                        label="Connect Timeout (s)"
                        help={
                            <>
                                <strong>Connect Timeout</strong> — how long ai_engine waits to establish the WebSocket to local_ai_server before giving up. Default 5.0s is fine for localhost / Docker network.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li>Bump to 10-15s if local_ai_server is cold-starting heavy models</li>
                                    <li>Lower (1-2s) for snappy failover when running multiple providers</li>
                                </ul>
                            </>
                        }
                        className="space-y-2"
                    >
                        <TextInput
                            type="number"
                            step="0.1"
                            value={numericInputValue(config.connect_timeout_sec, 5.0)}
                            onChange={(e) => handleChange('connect_timeout_sec', parseFloat(e.target.value))}
                        />
                    </Field></ProviderFormSection>
                    <ProviderFormSection tab="advanced"><Field
                        label="Response Timeout (s)"
                        help={
                            <>
                                <strong>Response Timeout</strong> — max wait for the local LLM to produce a reply after the user finishes speaking. If exceeded, the call falls back to a stall message.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li>5s works for tiny models (Qwen 0.5B) on modern CPU</li>
                                    <li>Raise to 15-30s for 1.5B+ models or no-GPU hardware</li>
                                    <li>Lower = faster failover but more false timeouts</li>
                                </ul>
                            </>
                        }
                        className="space-y-2"
                    >
                        <TextInput
                            type="number"
                            step="0.1"
                            value={numericInputValue(config.response_timeout_sec, 5.0)}
                            onChange={(e) => handleChange('response_timeout_sec', parseFloat(e.target.value))}
                        />
                    </Field></ProviderFormSection>
                    <ProviderFormSection tab="advanced"><Field
                        label="Mid-Call Reconnect Timeout (sec)"
                        help={
                            <>
                                <strong>Mid-Call Reconnect Timeout</strong> — if the local AI server WebSocket drops mid-call, how long (seconds) to keep trying to reconnect before playing an apology and hanging up. Default 20.
                            </>
                        }
                        className="space-y-2"
                    >
                        <TextInput
                            type="number"
                            step="1"
                            value={numericInputValue(config.mid_call_reconnect_timeout_sec, 20)}
                            onChange={(e) => handleChange('mid_call_reconnect_timeout_sec', parseInt(e.target.value))}
                        />
                    </Field></ProviderFormSection>
                    <ProviderFormSection tab="models"><div className="space-y-2">
                        <Field
                            label="Farewell Mode"
                            help={
                                <>
                                    <strong>Farewell Mode</strong> — how the goodbye message is delivered when the LLM signals end-of-call.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li><code>asterisk</code> — pre-recorded Asterisk sound file, reliable on any hardware</li>
                                        <li><code>tts</code> — generated by local TTS at hangup time. Only use if your hardware reliably produces LLM responses in &lt;5s</li>
                                    </ul>
                                </>
                            }
                        >
                            <Select
                                value={config.farewell_mode || 'asterisk'}
                                onChange={(e) => handleChange('farewell_mode', e.target.value)}
                            >
                                <option value="asterisk">Asterisk Sound (Reliable)</option>
                                <option value="tts">Local TTS (Fast Hardware)</option>
                            </Select>
                        </Field>
                        <p className="text-xs text-muted-foreground">
                            "asterisk" for slow hardware, "tts" for fast hardware (&lt;5s LLM response).
                        </p>
                    </div></ProviderFormSection>
                    <ProviderFormSection tab="advanced"><div className="space-y-2">
                        <Field
                            label="Farewell TTS Timeout (s)"
                            help={
                                <>
                                    <strong>Farewell TTS Timeout</strong> — only used when Farewell Mode is <code>tts</code>. How long to wait for the goodbye LLM+TTS pipeline before hanging up anyway.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li>Check ai_engine logs for LLM warmup time</li>
                                        <li>30s is safe; 10-15s works on faster hardware</li>
                                        <li>Disabled when Farewell Mode = <code>asterisk</code></li>
                                    </ul>
                                </>
                            }
                        >
                            <TextInput
                                type="number"
                                step="1"
                                value={numericInputValue(config.farewell_timeout_sec, 30.0)}
                                onChange={(e) => handleChange('farewell_timeout_sec', parseFloat(e.target.value))}
                                disabled={config.farewell_mode !== 'tts'}
                            />
                        </Field>
                        <p className="text-xs text-muted-foreground">
                            Only for TTS mode. Set based on LLM warmup time in logs.
                        </p>
                    </div></ProviderFormSection>
                    <ProviderFormSection tab="audio"><Field
                        label="Chunk Size (ms)"
                        help={
                            <>
                                <strong>Audio Chunk Size</strong> — size of audio frames streamed from Asterisk to local_ai_server, in milliseconds.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li>200ms is the default sweet spot for VAD + streaming STT</li>
                                    <li>Smaller (80-100ms) = lower latency, more CPU overhead</li>
                                    <li>Larger (300-500ms) = smoother on slow networks, slower barge-in</li>
                                </ul>
                            </>
                        }
                        className="space-y-2"
                    >
                        <TextInput
                            type="number"
                            value={numericInputValue(config.chunk_ms, 200)}
                            onChange={(e) => handleChange('chunk_ms', parseInt(e.target.value))}
                        />
                    </Field></ProviderFormSection>
                </div>
                <ProviderFormSection tab="models"><div className="flex items-center space-x-2 mt-2">
                    <Toggle
                        id="local_continuous_input"
                        checked={config.continuous_input ?? true}
                        onChange={(e) => handleChange('continuous_input', e.target.checked)}
                    />
                    <Field htmlFor="local_continuous_input" className="text-sm font-medium" label={<>Continuous Input</>} help="Stream caller audio continuously to the provider instead of gating input locally."><span/></Field>
                    <span className="text-xs text-muted-foreground">
                        — Keeps STT listening while AI speaks, enabling natural interruptions.
                    </span>
                </div></ProviderFormSection>
            </div>

            {/* STT Backend Settings */}
            {isSTT && (
                <div className="space-y-4">
                    <ProviderFormSection tab="models"><h4 className="font-semibold text-sm border-b pb-2">STT (Speech-to-Text)</h4></ProviderFormSection>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <ProviderFormSection tab="models"><Field
                            label="STT Backend"
                            help={
                                <>
                                    <strong>STT Backend</strong> — which speech-to-text engine runs locally.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li><code>faster_whisper</code> — CPU-friendly Whisper variant, auto-downloads models. Good default.</li>
                                        <li><code>whisper_cpp</code> — smaller footprint, ARM/edge-friendly, manual GGML download</li>
                                        <li><code>vosk</code> — lightweight, very low latency, lower accuracy than Whisper</li>
                                        <li><code>sherpa</code> — sherpa-onnx Zipformer streaming/offline, GPU-friendly</li>
                                        <li><code>kroko</code> — cloud STT (or embedded), low latency, needs API key</li>
                                        <li><code>tone</code> — T-one Russian phone-speech model</li>
                                    </ul>
                                </>
                            }
                            helpLink="https://github.com/SYSTRAN/faster-whisper"
                            helpLinkText="Faster-Whisper docs"
                            className="space-y-2"
                        >
                            <Select
                                value={config.stt_backend || 'vosk'}
                                onChange={(e) => handleChange('stt_backend', e.target.value)}
                            >
                                {/* Default option if loading */}
                                {loading && <option>Loading...</option>}

                                {/* Dynamic options based on available backends */}
                                {!loading && Object.keys(rawModelData.stt).map(backend => (
                                    <option key={backend} value={backend}>
                                        {backend.charAt(0).toUpperCase() + backend.slice(1)}
                                    </option>
                                ))}

                                {/* Fallback options if API fails or data empty */}
                                {!loading && Object.keys(rawModelData.stt).length === 0 && (
                                    <>
                                        <option value="vosk">Vosk (Local)</option>
                                        <option value="kroko">Kroko</option>
                                        <option value="sherpa">Sherpa-ONNX (Local)</option>
                                        <option value="tone">T-one</option>
                                    </>
                                )}
                            </Select>
                        </Field></ProviderFormSection>

                        {/* Vosk settings */}
                        {config.stt_backend === 'vosk' && (
                            <ProviderFormSection tab="models"><div className="space-y-2">
                                <div className="flex items-center gap-1.5">
                                    <Field className="text-sm font-medium" label={<>Vosk Model Path</>} help={
                                            <>
                                                <strong>Vosk Model Path</strong> — local filesystem path to the Vosk model directory.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Small EN model (~40MB): <code>vosk-model-small-en-us-0.15</code></li>
                                                    <li>Large EN (~1.8GB, higher accuracy): <code>vosk-model-en-us-0.22</code></li>
                                                    <li>Must be downloaded manually into <code>/app/models/stt/</code></li>
                                                </ul>
                                            </>
                                        } helpLink="https://alphacephei.com/vosk/models" helpLinkText="Vosk model catalog"><span/></Field>

                                </div>
                                <div className="relative">
                                    <TextInput
                                        type="text"
                                        value={config.stt_model || ''}
                                        onChange={(e) => handleChange('stt_model', e.target.value)}
                                        placeholder={getModelPathPlaceholder('vosk', 'stt')}
                                    />
                                    {/* Quick Select for Vosk Models */}
                                    {modelCatalog.stt.some((m: any) => m.backend === 'vosk') && (
                                        <div className="mt-1 text-xs text-muted-foreground">
                                            Available: {modelCatalog.stt.filter((m: any) => m.backend === 'vosk').map((m: any) => (
                                                <button
                                                    key={m.id || m.path}
                                                    type="button"
                                                    className="underline mr-2 text-primary"
                                                    onClick={() => handleChange('stt_model', m.path)}
                                                >
                                                    {m.path}
                                                </button>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            </div></ProviderFormSection>
                        )}

                        {/* Sherpa settings */}
                        {config.stt_backend === 'sherpa' && (
                            <>
                                <ProviderFormSection tab="models"><div className="space-y-2">
                                    <Field
                                        label="Sherpa Model Path"
                                        help={
                                            <>
                                                <strong>Sherpa-ONNX Model Path</strong> — directory containing the Zipformer/transducer ONNX model files.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Streaming Zipformer (online mode): low-latency English ASR</li>
                                                    <li>Offline (e.g. GigaAM): VAD-gated, higher accuracy for Russian</li>
                                                    <li>Models downloaded manually from sherpa-onnx releases</li>
                                                </ul>
                                            </>
                                        }
                                        helpLink="https://k2-fsa.github.io/sherpa/onnx/pretrained_models/index.html"
                                        helpLinkText="Sherpa-ONNX model catalog"
                                    >
                                        <TextInput
                                            type="text"
                                            value={config.sherpa_model_path || ''}
                                            onChange={(e) => handleChange('sherpa_model_path', e.target.value)}
                                            placeholder={getModelPathPlaceholder('sherpa', 'stt')}
                                        />
                                    </Field>
                                    {modelCatalog.stt.some((m: any) => m.backend === 'sherpa') && (
                                        <div className="mt-1 text-xs text-muted-foreground">
                                            Available: {modelCatalog.stt.filter((m: any) => m.backend === 'sherpa').map((m: any) => (
                                                <button
                                                    key={m.id || m.path}
                                                    type="button"
                                                    className="underline mr-2 text-primary"
                                                    onClick={() => handleChange('sherpa_model_path', m.path)}
                                                >
                                                    {m.path}
                                                </button>
                                            ))}
                                        </div>
                                    )}
                                </div></ProviderFormSection>
                                <ProviderFormSection tab="models"><Field
                                    label="Model Type"
                                    help={
                                        <>
                                            <strong>Sherpa Model Type</strong> — streaming vs offline recognition mode.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>online</code> — partial transcripts during speech, lowest latency, streaming Zipformer</li>
                                                <li><code>offline</code> — VAD-gated batch recognition, requires Silero VAD model, higher accuracy (e.g. GigaAM)</li>
                                            </ul>
                                        </>
                                    }
                                    className="space-y-2"
                                >
                                    <Select
                                        value={config.sherpa_model_type || 'online'}
                                        onChange={(e) => handleChange('sherpa_model_type', e.target.value)}
                                    >
                                        <option value="online">Online (Streaming)</option>
                                        <option value="offline">Offline (VAD-gated, e.g. GigaAM)</option>
                                    </Select>
                                </Field></ProviderFormSection>
                                {config.sherpa_model_type === 'offline' && (
                                    <ProviderFormSection tab="advanced"><div className="space-y-2">
                                        <Field
                                            label="Silero VAD Model Path"
                                            help={
                                                <>
                                                    <strong>Silero VAD Model Path</strong> — required for sherpa offline mode. Silero is a neural voice-activity detector that segments speech for batch recognition.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Single ONNX file (~2MB)</li>
                                                        <li>Default: <code>/app/models/vad/silero_vad.onnx</code></li>
                                                        <li>Download from sherpa-onnx releases page</li>
                                                    </ul>
                                                </>
                                            }
                                            helpLink="https://github.com/snakers4/silero-vad"
                                            helpLinkText="Silero VAD repo"
                                        >
                                            <TextInput
                                                type="text"
                                                value={config.sherpa_vad_model_path || ''}
                                                onChange={(e) => handleChange('sherpa_vad_model_path', e.target.value)}
                                                placeholder="/app/models/vad/silero_vad.onnx"
                                            />
                                        </Field>
                                        <p className="text-xs text-muted-foreground">
                                            Required for offline mode. Download from sherpa-onnx releases.
                                        </p>
                                    </div></ProviderFormSection>
                                )}
                                {config.sherpa_model_type === 'offline' && (
                                    <ProviderFormSection tab="models"><p className="text-sm text-muted-foreground">
                                        SenseVoice language and punctuation are global Local AI settings.
                                        Configure and apply them on the <Link className="text-primary underline" to="/models">Models page</Link> or{' '}
                                        <Link className="text-primary underline" to="/env#local-ai">Environment page</Link>.
                                        Saving this provider does not apply these settings.
                                    </p></ProviderFormSection>
                                )}
                            </>
                        )}

                        {config.stt_backend === 'tone' && (
                            <>
                                <ProviderFormSection tab="models"><div className="space-y-2">
                                    <Field
                                        label="T-one Model Path"
                                        help={
                                            <>
                                                <strong>T-one Model Path</strong> — directory with the T-one Russian phone-speech ASR model. Optimized for 8kHz telephony audio.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default: <code>/app/models/stt/t-one</code></li>
                                                    <li>Russian-only — pick a different backend for English calls</li>
                                                </ul>
                                            </>
                                        }
                                    >
                                        <TextInput
                                            type="text"
                                            value={config.tone_model_path || ''}
                                            onChange={(e) => handleChange('tone_model_path', e.target.value)}
                                            placeholder={getModelPathPlaceholder('tone', 'stt')}
                                        />
                                    </Field>
                                    {modelCatalog.stt.some((m: any) => m.backend === 'tone') && (
                                        <div className="mt-1 text-xs text-muted-foreground">
                                            Available: {modelCatalog.stt.filter((m: any) => m.backend === 'tone' && !String(m.path || '').endsWith('kenlm.bin')).map((m: any) => (
                                                <button
                                                    key={m.id || m.path}
                                                    type="button"
                                                    className="underline mr-2 text-primary"
                                                    onClick={() => handleChange('tone_model_path', m.path)}
                                                >
                                                    {m.path}
                                                </button>
                                            ))}
                                        </div>
                                    )}
                                </div></ProviderFormSection>
                                <ProviderFormSection tab="models"><Field
                                    label="Decoder"
                                    help={
                                        <>
                                            <strong>T-one Decoder</strong> — how the acoustic-model logits are decoded into text.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>beam_search</code> — uses a KenLM language model, higher accuracy</li>
                                                <li><code>greedy</code> — fastest, no LM needed, slightly lower accuracy</li>
                                            </ul>
                                        </>
                                    }
                                    className="space-y-2"
                                >
                                    <Select
                                        value={config.tone_decoder_type || 'beam_search'}
                                        onChange={(e) => handleChange('tone_decoder_type', e.target.value)}
                                    >
                                        <option value="beam_search">Beam Search</option>
                                        <option value="greedy">Greedy</option>
                                    </Select>
                                </Field></ProviderFormSection>
                                {(config.tone_decoder_type || 'beam_search') === 'beam_search' && (
                                    <ProviderFormSection tab="models"><Field
                                        label="KenLM Path"
                                        help={
                                            <>
                                                <strong>KenLM Language Model Path</strong> — n-gram LM binary used by beam-search decoding to boost accuracy.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Bundled with the T-one model release</li>
                                                    <li>Only used when Decoder = <code>beam_search</code></li>
                                                </ul>
                                            </>
                                        }
                                        className="space-y-2"
                                    >
                                        <TextInput
                                            type="text"
                                            value={config.tone_kenlm_path || ''}
                                            onChange={(e) => handleChange('tone_kenlm_path', e.target.value)}
                                            placeholder="/app/models/stt/t-one/kenlm.bin"
                                        />
                                    </Field></ProviderFormSection>
                                )}
                            </>
                        )}

                        {config.stt_backend === 'faster_whisper' && (
                            <ProviderFormSection tab="models"><div className="space-y-2">
                                <Field
                                    label="Language"
                                    help={
                                        <>
                                            <strong>Faster-Whisper Language</strong> — ISO 639-1 code passed to the Whisper model to skip auto-detection (faster, more accurate).
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>en</code> for English (default), <code>es</code> Spanish, <code>fr</code> French, <code>de</code> German, <code>ru</code> Russian, etc.</li>
                                                <li>Leave blank to auto-detect (slower first turn)</li>
                                                <li>Only English models (<code>*.en</code>) ignore this field</li>
                                            </ul>
                                        </>
                                    }
                                    helpLink="https://github.com/openai/whisper#available-models-and-languages"
                                    helpLinkText="Whisper language list"
                                >
                                    <TextInput
                                        type="text"
                                        value={config.faster_whisper_language || 'en'}
                                        onChange={(e) => handleChange('faster_whisper_language', e.target.value)}
                                        placeholder="en"
                                    />
                                </Field>
                                <p className="text-xs text-muted-foreground">
                                    ISO 639-1 code (e.g. en, ru, es). Leave as &quot;en&quot; for English.
                                </p>
                            </div></ProviderFormSection>
                        )}

                        {config.stt_backend === 'whisper_cpp' && (
                            <ProviderFormSection tab="models"><div className="space-y-2">
                                <Field
                                    label="Language"
                                    help={
                                        <>
                                            <strong>whisper.cpp Language</strong> — ISO 639-1 code for the whisper.cpp inference engine.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>en</code> default; supports same languages as Whisper</li>
                                                <li>Use blank or <code>auto</code> for detection</li>
                                            </ul>
                                        </>
                                    }
                                    helpLink="https://github.com/ggerganov/whisper.cpp"
                                    helpLinkText="whisper.cpp docs"
                                >
                                    <TextInput
                                        type="text"
                                        value={config.whisper_cpp_language || 'en'}
                                        onChange={(e) => handleChange('whisper_cpp_language', e.target.value)}
                                        placeholder="en"
                                    />
                                </Field>
                                <p className="text-xs text-muted-foreground">
                                    ISO 639-1 code (e.g. en, ru, es). Leave as &quot;en&quot; for English.
                                </p>
                            </div></ProviderFormSection>
                        )}

                        {/* Kroko settings - Cloud or Local */}
                        {config.stt_backend === 'kroko' && (
                            <>
                                <ProviderFormSection tab="connection"><div className="space-y-2">
                                    <div className="flex items-center gap-1.5">
                                        <Field className="text-sm font-medium" label={<>Kroko Model</>} help={
                                                <>
                                                    <strong>Kroko Model</strong> — selects Cloud vs Embedded Kroko ASR.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Leave blank → <strong>Cloud mode</strong> (uses Kroko URL + API key below)</li>
                                                        <li>Set a local path → <strong>Embedded mode</strong> (runs Kroko inside local_ai_server, no egress)</li>
                                                    </ul>
                                                </>
                                            } helpLink="https://docs.kroko.ai/" helpLinkText="Kroko docs"><span/></Field>

                                    </div>
                                    <div className="relative">
                                        <TextInput
                                            type="text"
                                            value={config.stt_model || ''}
                                            onChange={(e) => handleChange('stt_model', e.target.value)}
                                            placeholder="Leave empty for Cloud, or enter path for Embedded"
                                        />
                                        {/* Quick Select for Kroko Models */}
                                        {modelCatalog.stt.some((m: any) => m.backend === 'kroko') && (
                                            <div className="mt-1 text-xs text-muted-foreground">
                                                Available: {modelCatalog.stt
                                                    .filter((m: any) => m.backend === 'kroko')
                                                    .map((m: any) => (
                                                        <button
                                                            key={m.id}
                                                            type="button"
                                                            className="underline mr-2 text-primary"
                                                            onClick={() => {
                                                                if (m.id === 'kroko_cloud') {
                                                                    handleChange('stt_model', '');
                                                                    handleChange('kroko_url', m.path);
                                                                } else {
                                                                    handleChange('stt_model', m.path);
                                                                }
                                                            }}
                                                        >
                                                            {m.name}
                                                        </button>
                                                    ))}
                                            </div>
                                        )}
                                    </div>
                                </div></ProviderFormSection>

                                {/* Only show URL/Key if NO local model path is set (Cloud Mode) */}
                                {!config.stt_model && (
                                    <>
                                        <ProviderFormSection tab="models"><Field
                                            label="Kroko URL"
                                            help={
                                                <>
                                                    <strong>Kroko Cloud WebSocket URL</strong> — endpoint for streaming transcription.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Default: <code>wss://app.kroko.ai/api/v1/transcripts/streaming</code></li>
                                                        <li>Only used in Cloud mode (when Kroko Model path is empty)</li>
                                                    </ul>
                                                </>
                                            }
                                            className="space-y-2"
                                        >
                                            <TextInput
                                                type="text"
                                                value={config.kroko_url || 'wss://app.kroko.ai/api/v1/transcripts/streaming'}
                                                onChange={(e) => handleChange('kroko_url', e.target.value)}
                                            />
                                        </Field></ProviderFormSection>
                                        <ProviderFormSection tab="connection"><ProviderCredentialGuide field="KROKO_API_KEY"/></ProviderFormSection>
                                        <ProviderFormSection tab="connection"><Field
                                            label="Kroko API Key"
                                            help={
                                                <>
                                                    <strong>Kroko API Key</strong> — auth token for Kroko Cloud STT. Sign up at kroko.ai to get one.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Not needed in Embedded mode</li>
                                                        <li>Recommend storing via env var, referenced like <code>${'${KROKO_API_KEY}'}</code></li>
                                                    </ul>
                                                </>
                                            }
                                            className="space-y-2"
                                        >
                                            <TextInput
                                                type="password"
                                                value={config.kroko_api_key || ''}
                                                onChange={(e) => handleChange('kroko_api_key', e.target.value)}
                                                placeholder="Your Kroko API key"
                                            />
                                        </Field></ProviderFormSection>
                                    </>
                                )}

                                <ProviderFormSection tab="models"><Field
                                    label="Language"
                                    help={
                                        <>
                                            <strong>Kroko Language</strong> — BCP-47 locale tag for Kroko ASR. Pick the closest match to your callers' accent.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>en-US</code> default for North America</li>
                                                <li><code>en-GB</code>, <code>es-ES</code>, <code>fr-FR</code>, <code>de-DE</code> also supported</li>
                                            </ul>
                                        </>
                                    }
                                    className="space-y-2"
                                >
                                    <Select
                                        value={config.kroko_language || 'en-US'}
                                        onChange={(e) => handleChange('kroko_language', e.target.value)}
                                    >
                                        <option value="en-US">English (US)</option>
                                        <option value="en-GB">English (UK)</option>
                                        <option value="es-ES">Spanish</option>
                                        <option value="fr-FR">French</option>
                                        <option value="de-DE">German</option>
                                    </Select>
                                </Field></ProviderFormSection>
                            </>
                        )}
                    </div>
                </div>
            )}

            {/* TTS Backend Settings */}
            {isTTS && (
                <ProviderFormSection tab="models"><div className="space-y-4">
                    <h4 className="font-semibold text-sm border-b pb-2">TTS (Text-to-Speech)</h4>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <Field
                            label="TTS Backend"
                            help={
                                <>
                                    <strong>TTS Backend</strong> — which text-to-speech engine generates voice output.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li><code>piper</code> — fast, low-cost local TTS, runs well on CPU. Good default.</li>
                                        <li><code>kokoro</code> — higher-quality 82M-parameter model, 30+ voices. Local or Web API mode.</li>
                                        <li><code>matcha</code> — Matcha-TTS via sherpa-onnx, neural vocoder, mid-range quality/speed</li>
                                        <li><code>elevenlabs</code> — cloud fallback, premium quality, needs API key</li>
                                    </ul>
                                </>
                            }
                            helpLink="https://github.com/rhasspy/piper"
                            helpLinkText="Piper docs"
                            className="space-y-2"
                        >
                            <Select
                                value={config.tts_backend || 'piper'}
                                onChange={(e) => handleChange('tts_backend', e.target.value)}
                            >
                                {/* Dynamic options based on available backends */}
                                {!loading && Object.keys(rawModelData.tts).map(backend => (
                                    <option key={backend} value={backend}>
                                        {backend.charAt(0).toUpperCase() + backend.slice(1)}
                                    </option>
                                ))}

                                {/* Fallback options */}
                                {!loading && Object.keys(rawModelData.tts).length === 0 && (
                                    <>
                                        <option value="piper">Piper (Local)</option>
                                        <option value="kokoro">Kokoro (Local, Premium)</option>
                                    </>
                                )}
                            </Select>
                        </Field>

                        {/* Piper settings */}
                        {(config.tts_backend || 'piper') === 'piper' && (
                            <div className="space-y-2">
                                <Field
                                    label="Piper Voice Path"
                                    help={
                                        <>
                                            <strong>Piper Voice Path</strong> — ONNX voice model file. Each voice has a paired <code>.onnx.json</code> config alongside.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>en_US-lessac-medium.onnx</code> — neutral US English, recommended default</li>
                                                <li><code>en_US-amy-medium.onnx</code> — female US English</li>
                                                <li><code>en_US-ryan-high.onnx</code> — higher-quality male US, slower</li>
                                                <li>Download voices manually to <code>/app/models/tts/</code></li>
                                            </ul>
                                        </>
                                    }
                                    helpLink="https://github.com/rhasspy/piper/blob/master/VOICES.md"
                                    helpLinkText="Piper voices list"
                                >
                                    <TextInput
                                        type="text"
                                        value={config.tts_voice || ''}
                                        onChange={(e) => handleChange('tts_voice', e.target.value)}
                                        placeholder={getModelPathPlaceholder('piper', 'tts')}
                                    />
                                </Field>
                                {modelCatalog.tts.some((m: any) => m.backend === 'piper') && (
                                    <div className="mt-1 text-xs text-muted-foreground flex flex-wrap gap-2">
                                        <span>Use:</span>
                                        {modelCatalog.tts.filter((m: any) => m.backend === 'piper').map((m: any) => (
                                            <button
                                                key={m.id}
                                                type="button"
                                                className="underline text-primary"
                                                onClick={() => handleChange('tts_voice', m.path)}
                                                title={m.name}
                                            >
                                                {m.name}
                                            </button>
                                        ))}
                                    </div>
                                )}
                            </div>
                        )}

                        {/* Kokoro settings */}
                        {config.tts_backend === 'kokoro' && (
                            <>
                                <p className="text-sm text-muted-foreground">Kokoro voice and language are shared Local AI server settings. Change them in <Link to="/env#local-ai" className="text-primary underline">System → Environment</Link> and recreate Local AI, or use the global <Link to="/models" className="text-primary underline">Models</Link> switch. Saving this provider does not switch the running server.</p>
                                <Field
                                    label="Kokoro Voice (server setting)"
                                    htmlFor="kokoro-voice"
                                    help={
                                        <>
                                            <strong>Kokoro Voice</strong> — the server voice is shown when connected; otherwise the saved provider hint is shown. Change the effective setting in System → Environment or Models.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>af_heart</code> — warm female (default)</li>
                                                <li><code>af_bella</code>, <code>af_nicole</code>, <code>af_sarah</code>, <code>af_sky</code> — varied female</li>
                                                <li><code>am_adam</code>, <code>am_michael</code> — male American</li>
                                                <li><code>bf_emma</code>, <code>bm_george</code> — British accents</li>
                                            </ul>
                                        </>
                                    }
                                    helpLink="https://huggingface.co/hexgrad/Kokoro-82M"
                                    helpLinkText="Kokoro model card"
                                    className="space-y-2"
                                >
                                    <Select
                                        id="kokoro-voice"
                                        value={kokoroDisplayedVoice}
                                        disabled
                                    >
                                        {!kokoroVoices.includes(kokoroDisplayedVoice) && <option value={kokoroDisplayedVoice}>{kokoroDisplayedVoice} (custom/current)</option>}
                                        {/* Prefer installed voices; the verified catalog is the offline fallback. */}
                                        {kokoroVoices.map(voice => <option key={voice} value={voice}>{voice}</option>)}
                                    </Select>
                                </Field>

                                <div className="space-y-2">
                                    <Field label="Kokoro Language" htmlFor="kokoro-language" help="Select the language code used for Kokoro speech synthesis.">
                                        <Select id="kokoro-language" value={kokoroDisplayedLanguage} disabled>
                                            {!KOKORO_LANGUAGE_OPTIONS.some(option => option.value === kokoroDisplayedLanguage) && <option value={kokoroDisplayedLanguage}>{kokoroDisplayedLanguage} (current)</option>}
                                            {KOKORO_LANGUAGE_OPTIONS.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
                                        </Select>
                                    </Field>
                                    <p className="text-xs text-muted-foreground">System → Environment selects this automatically with the stock voice. Provider hints do not change server-global phonemization.</p>
                                </div>
                                <div className="space-y-2">
                                    <Field
                                        label="Model Path"
                                        help={
                                            <>
                                                <strong>Kokoro Model Path</strong> — directory with the Kokoro-82M ONNX model and voice files.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default: <code>/app/models/tts/kokoro</code></li>
                                                    <li>Local mode runs entirely inside local_ai_server (no egress)</li>
                                                    <li>Leave blank + set <code>kokoro_mode=hf</code> to use HuggingFace Web API instead</li>
                                                </ul>
                                            </>
                                        }
                                    >
                                        <TextInput
                                            type="text"
                                            value={config.kokoro_model_path || ''}
                                            readOnly
                                            placeholder={getModelPathPlaceholder('kokoro', 'tts')}
                                        />
                                    </Field>
                                    {modelCatalog.tts.some((m: any) => m.id === 'kokoro_82m') && (
                                        <div className="mt-1 text-xs text-muted-foreground">
                                            Available: {modelCatalog.tts.filter((m: any) => m.id === 'kokoro_82m').map((m: any) => (
                                                <span
                                                    key={m.id}
                                                    className="mr-2"
                                                >
                                                    {m.path}
                                                </span>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            </>
                        )}

                        {/* Matcha settings */}
                        {config.tts_backend === 'matcha' && (
                            <>
                                <Field
                                    label="Model Path"
                                    help={
                                        <>
                                            <strong>Matcha-TTS Model Path</strong> — ONNX acoustic model file (predicts mel-spectrograms from text).
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>Example: <code>matcha-icefall-en_US-ljspeech/model-steps-3.onnx</code></li>
                                                <li>Paired with a separate vocoder ONNX (see below)</li>
                                                <li>Distributed via sherpa-onnx releases</li>
                                            </ul>
                                        </>
                                    }
                                    helpLink="https://github.com/k2-fsa/sherpa-onnx"
                                    helpLinkText="sherpa-onnx docs"
                                    className="space-y-2"
                                >
                                    <TextInput
                                        type="text"
                                        value={config.matcha_model_path || ''}
                                        onChange={(e) => handleChange('matcha_model_path', e.target.value)}
                                        placeholder="/app/models/tts/matcha-icefall-en_US-ljspeech/model-steps-3.onnx"
                                    />
                                </Field>
                                <Field
                                    label="Vocoder Path"
                                    help={
                                        <>
                                            <strong>Vocoder Path</strong> — HiFi-GAN or similar neural vocoder that turns mel-spectrograms into audio waveforms.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>Example: <code>hifigan_v2.onnx</code>, ships with the Matcha bundle</li>
                                                <li>Must match the acoustic model's sample rate</li>
                                            </ul>
                                        </>
                                    }
                                    className="space-y-2"
                                >
                                    <TextInput
                                        type="text"
                                        value={config.matcha_vocoder_path || ''}
                                        onChange={(e) => handleChange('matcha_vocoder_path', e.target.value)}
                                        placeholder="/app/models/tts/matcha-icefall-en_US-ljspeech/hifigan_v2.onnx"
                                    />
                                </Field>
                                <div className="space-y-2">
                                    <Field
                                        label="Speed"
                                        help={
                                            <>
                                                <strong>Matcha Speech Speed</strong> — multiplier on synthesis tempo.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li><code>1.0</code> — natural speed (default)</li>
                                                    <li><code>0.8</code> — slower, more deliberate</li>
                                                    <li><code>1.2-1.5</code> — faster, used for urgent agent personas</li>
                                                </ul>
                                            </>
                                        }
                                    >
                                        <TextInput
                                            type="number"
                                            step="0.1"
                                            min="0.5"
                                            max="2.0"
                                            value={config.matcha_speed || 1.0}
                                            onChange={(e) => handleChange('matcha_speed', parseFloat(e.target.value))}
                                        />
                                    </Field>
                                    <p className="text-xs text-muted-foreground">1.0 = normal speed</p>
                                </div>
                            </>
                        )}
                    </div>
                </div></ProviderFormSection>
            )}

            {/* LLM Settings */}
            {isLLM && (
                <ProviderFormSection tab="models"><div className="space-y-4">
                    <h4 className="font-semibold text-sm border-b pb-2">LLM (Large Language Model)</h4>
                    <div className="space-y-2">
                        <Field
                            label="Max Tokens"
                            help={
                                <>
                                    <strong>Max Tokens</strong> — upper bound on tokens the local LLM may emit per response.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li>150 is the default — keeps replies short for voice (~1-2 sentences)</li>
                                        <li>Raise for verbose models; lower to cap runaway generation</li>
                                        <li>Actual model (e.g. Qwen2.5 0.5B/1.5B GGUF) is set via env vars on local_ai_server</li>
                                    </ul>
                                </>
                            }
                            helpLink="https://github.com/ggerganov/llama.cpp"
                            helpLinkText="llama.cpp docs"
                        >
                            <TextInput
                                type="number"
                                value={config.max_tokens || 150}
                                onChange={(e) => handleChange('max_tokens', parseInt(e.target.value))}
                            />
                        </Field>
                        <p className="text-xs text-muted-foreground">
                            Uses local model configured via Environment variables.
                        </p>
                    </div>
                </div></ProviderFormSection>
            )}

            <ProviderFormSection tab="connection"><div className="flex items-center space-x-2">
                <Toggle
                    id="enabled"
                    checked={config.enabled ?? true}
                    onChange={(e) => handleChange('enabled', e.target.checked)}
                />
                <Field htmlFor="enabled" className="text-sm font-medium" label={<>Enabled</>} help="Enable this provider for new calls. Existing calls continue with their current settings."><span/></Field>
            </div></ProviderFormSection>
        </div>
    );
};

export default LocalProviderForm;
