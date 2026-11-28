import {useLocation, useNavigate, useSearchParams} from 'react-router-dom';
import {TabStrip} from '../components/shell/TabStrip';
import {SettingsPage} from '../components/shell/SettingsPage';
import {ProviderOverview, type ProviderCost} from '../components/config/providers/ProviderOverview';
import {ProviderSettingsSections, ProviderFormSection, type ProviderSettingsTab} from '../components/config/providers/ProviderSettingsSections';
import type {ProviderSummary} from '../components/config/providers/providerSummary';
import { showServiceRecovery, serviceRefusalMessage } from '../utils/serviceRecovery';
import {ConnectionSettings} from '../components/config/ConnectionSettings';
import {SetPerAgentNotice, omitUnusedText, useTextOwnership} from '../components/config/SetPerAgentNotice';
import {useResourceConfig} from '../hooks/useResourceConfig';
import {useSettingsForm, type SaveResult} from '../hooks/useSettingsForm';
import {SaveBar} from '../components/ui/SaveBar';
import {Button, Field, PageHeader, Select, Skeleton, TextInput} from '../components/ui';
import AssistantSettings from '../components/assistant/AssistantSettings';
import { providerDefault } from '../config/providerCatalog';
import { connectionRecoveryError } from '../utils/connectionRecovery';
import React, { useState, useEffect, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { loadConfigYaml } from '../utils/configCache';
import { Plus, Settings, Trash2, Server, AlertCircle, CheckCircle2, Loader2, RefreshCw, Wand2, Star } from 'lucide-react';
import { YamlErrorBanner } from '../components/ui/YamlErrorBanner';
import { ConfigSection } from '../components/ui/ConfigSection';
import { ConfigCard } from '../components/ui/ConfigCard';
import { Modal } from '../components/ui/Modal';
import HelpTooltip from '../components/ui/HelpTooltip';
import { useRestartRequired } from '../hooks/useRestartRequired';
import { localAIStatusFromLiveSnapshot } from '../utils/liveStatus';
import AudioResetButton from '../components/config/AudioResetButton';
import AudioEnvironmentOverrideWarning from '../components/config/AudioEnvironmentOverrideWarning';

// Provider Forms
import GenericProviderForm from '../components/config/providers/GenericProviderForm';
import LocalProviderForm from '../components/config/providers/LocalProviderForm';
import OllamaProviderForm from '../components/config/providers/OllamaProviderForm';
import OpenAIRealtimeProviderForm from '../components/config/providers/OpenAIRealtimeProviderForm';
import DeepgramProviderForm from '../components/config/providers/DeepgramProviderForm';
import GoogleLiveProviderForm from '../components/config/providers/GoogleLiveProviderForm';
import { grokSpeechSettingsForSave } from '../utils/grokSpeechSettings';
import GrokProviderForm from '../components/config/providers/GrokProviderForm';
import OpenAIProviderForm from '../components/config/providers/OpenAIProviderForm';
import ElevenLabsProviderForm from '../components/config/providers/ElevenLabsProviderForm';
import TelnyxProviderForm from '../components/config/providers/TelnyxProviderForm';
import AzureProviderForm from '../components/config/providers/AzureProviderForm';
import { Capability, capabilityFromKey, ensureModularKey, isFullAgentProvider, getEffectiveFullAgentKind } from '../utils/providerNaming';
import { GOOGLE_LIVE_DEFAULT_MODEL } from '../utils/googleLiveModels';
import { enforceOpenAIRealtimeGaAudioContract } from '../utils/providerAudioContracts';

const stripModularSuffix = (name: string): string => (name || '').replace(/_(stt|llm|tts)$/i, '');
const FULL_AGENT_TYPES = ['openai_realtime', 'deepgram', 'google_live', 'elevenlabs_agent', 'grok', 'local'];
const providerLabel = (name: string, provider: any): string => provider?.display_name || provider?.customer || name;
const testFingerprint = (provider: any): string => {
    const { name: _name, ...values } = provider || {};
    return JSON.stringify(values);
};
const testErrorMessage = (error: any): string => {
    const detail = error?.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail.message === 'string') return detail.message;
    return 'Connection failed';
};

const providerTabs=[{id:'connection',label:'Connection'},{id:'models',label:'Models & voice'},{id:'audio',label:'Audio'},{id:'advanced',label:'Advanced'}] as const;
function ProviderEditor({page,name,pills,backTo,children,...props}:React.ComponentProps<typeof Modal>&{page:boolean;name:string;pills:React.ReactNode;backTo:string}) {
 if(!props.isOpen)return null;
 if(!page)return <Modal {...props}>{children}</Modal>;
 return <section aria-label={String(props.title)}><SettingsPage back={{to:backTo,label:'Back to Providers'}} eyebrow="Provider settings" name={name} pills={pills} actions={<>{props.headerActions}<Button variant="secondary" disabled={props.busy} onClick={()=>props.onClose()}>Close settings</Button></>} onSave={()=>{}} tabs={providerTabs}>
  {props.footer}{children}
 </SettingsPage></section>;
}
function referenceErrorMessage(error: unknown, fallback: string): string {
    const data = (error as {response?: {data?: {detail?: unknown; agents?: unknown}}})?.response?.data;
    if (typeof data?.detail === 'string') {
        const agents = Array.isArray(data.agents) ? data.agents.filter((name): name is string => typeof name === 'string') : [];
        return data.detail + (agents.length ? ': ' + agents.join(', ') : '');
    }
    return error instanceof Error && !axios.isAxiosError?.(error) ? error.message : fallback;
}

const ProvidersPage: React.FC = () => {
    const [deleteError, setDeleteError] = useState<string | null>(null);
    const navigate=useNavigate();
    const location=useLocation();
    const [params]=useSearchParams();
    const rawProviderKey=location.pathname.startsWith('/providers/')?location.pathname.slice('/providers/'.length):null;
    let routeProviderKey:string|null=null;
    try {routeProviderKey=rawProviderKey?decodeURIComponent(rawProviderKey):null;}catch {routeProviderKey=rawProviderKey;}
    const activeTab=params.get('tab')==='modular'?'modular':'full';
    const settingsTab:ProviderSettingsTab=providerTabs.find(tab=>tab.id===params.get('tab'))?.id??'connection';
    const [period,setPeriod]=useState('all');
    const [typeFilter,setTypeFilter]=useState('all');
    const [statusFilter,setStatusFilter]=useState('all');
    const [summary,setSummary]=useState<ProviderSummary|null>(null);
    const [summaryUnavailable,setSummaryUnavailable]=useState(false);
    const [cost,setCost]=useState<ProviderCost|null>(null);
    const [costUnavailable,setCostUnavailable]=useState(false);
    const [healthChecked,setHealthChecked]=useState<number|null>(null);
    const [clock,setClock]=useState(Date.now());
    useEffect(()=>{const tick=setInterval(()=>setClock(Date.now()),1000);return ()=>clearInterval(tick);},[]);
    useEffect(()=>{
      let current=true;
      setSummary(null);setCost(null);setSummaryUnavailable(false);setCostUnavailable(false);
      axios.get('/api/calls/summary/by-provider',{params:{period:period==='today'?'all':period,...(period==='today'?{start_date:new Date().toISOString().slice(0,10)}:{})}}).then(({data})=>{if(current)setSummary(data);}).catch(()=>{if(current)setSummaryUnavailable(true);});
      axios.get('/api/providers/cost-estimate',{params:{period,tab:activeTab}}).then(({data})=>{if(current)setCost(data);}).catch(()=>{if(current)setCostUnavailable(true);});
      return ()=>{current=false;};
    },[period,activeTab]);
    const { confirm } = useConfirmDialog();
    const directory = useResourceConfig('providers');
    const ownership = useTextOwnership();
    const report = ownership.error ? undefined : ownership.data;
    const config = directory.query.data?.config ?? {};
    const yamlError = directory.query.data?.yamlError;
    const error = directory.query.error ? 'Could not refresh configuration. Try again.' : null;
    const editorDocument = useRef(config);
    const [editingProvider, setEditingProvider] = useState<string | null>(null);
    const [assistantDocument, setAssistantDocument] = useState<typeof config | null>(null);
    const editingProviderRef = useRef<string | null>(null);
    const editorGenerationRef = useRef(0);
    const form = useSettingsForm<any>({
        initial: () => ({}), load: async () => ({}), active: !!editingProvider, preservesSectionNavigation: true, save: handleSaveProvider,
    });
    const providerForm = form.value ?? {};
    const setProviderForm = form.setValue;
    const [lastSave,setLastSave] = useState<SaveResult>();
    async function closeEditor() {
        if (form.saving) return;
        if (form.dirty && !await confirm({title:'Discard changes?',description:'Your unsaved provider settings will be discarded.',confirmText:'Discard changes',variant:'destructive'})) return;
        form.begin({});
        updateEditingProvider(null);
        if(routeProviderKey)navigate(`/providers?tab=${isFullAgentProvider(config.providers?.[routeProviderKey],routeProviderKey)?'full':'modular'}`);
    }

    const deletedProviderFieldsRef = useRef<Set<string>>(new Set());
    const [isNewProvider, setIsNewProvider] = useState(false);
    const [testingProviders, setTestingProviders] = useState<Set<string>>(new Set());
    const [testResults, setTestResults] = useState<{ [key: string]: { success: boolean; message: string; fingerprint: string } | undefined }>({});
    const providerFormRef = useRef(providerForm);
    const configRef = useRef(config);
    providerFormRef.current = providerForm;
    configRef.current = config;
    const testRequestRef = useRef(new Map<string, number>());
    const getTestResult = (name: string, provider: any) => {
        const result = testResults[name];
        return result?.fingerprint === testFingerprint(provider) ? result : undefined;
    };
    const [showAddProvidersModal, setShowAddProvidersModal] = useState(false);
    const [selectedTemplates, setSelectedTemplates] = useState<string[]>([]);
    const { restartRequired, refetch } = useRestartRequired();
    const [restartingEngine, setRestartingEngine] = useState(false);
    const [localAIStatus, setLocalAIStatus] = useState<any>(null);
    const [providerHealth, setProviderHealth] = useState<Record<string, { status: string; total: number; failures: number; summary: string }>>({});
    const [providerHealthUnavailable, setProviderHealthUnavailable] = useState(false);

    useEffect(() => {
        fetchProviderHealth();
        const healthInterval = setInterval(fetchProviderHealth, 30000);
        // Fetch local AI status for live model info on cards
        const fetchLocalStatus = async () => {
            try {
                const [liveStatusRes, healthRes] = await Promise.allSettled([
                    axios.get('/api/system/live-status'),
                    axios.get('/api/system/health'),
                ]);
                if (liveStatusRes.status === 'fulfilled') {
                    const liveLocalAI = localAIStatusFromLiveSnapshot(liveStatusRes.value.data);
                    if (liveLocalAI?.connected) {
                        setLocalAIStatus(liveLocalAI.details);
                        return;
                    }
                }
                if (healthRes.status === 'fulfilled' && healthRes.value.data?.local_ai_server?.status === 'connected') {
                    setLocalAIStatus(healthRes.value.data.local_ai_server.details);
                }
            } catch { /* ignore */ }
        };
        fetchLocalStatus();
        const interval = setInterval(fetchLocalStatus, 15000);
        return () => { clearInterval(interval); clearInterval(healthInterval); };
    }, []);

    const updateEditingProvider = (providerKey: string | null) => {
        deletedProviderFieldsRef.current.clear();
        editorGenerationRef.current += 1;
        editingProviderRef.current = providerKey;
        setEditingProvider(providerKey);
    };

    const handleProviderAudioResetComplete = async (resetProvider: string, generation:number) => {
        const fresh = await loadConfigYaml(true);
        await directory.query.refetch();
        const refreshed = fresh.yamlError ? undefined : fresh.config;
        await refetch();
        if (refreshed && editingProviderRef.current === resetProvider && editorGenerationRef.current===generation) {
            const providerData = refreshed.providers?.[resetProvider];
            if (providerData) {
                editorDocument.current = refreshed;
                form.begin({ ...providerData, name: resetProvider });
            }
        }
    };

    const fetchProviderHealth = async () => {
        try {
            const res = await axios.get('/api/providers/health');
            setProviderHealth(res.data?.providers || {});
            setProviderHealthUnavailable(false);
            setHealthChecked(Date.now());
        } catch {
            setProviderHealth({});
            setProviderHealthUnavailable(true);
        }
    };

    // Shared health dot indicator used by both Full Agent and Modular provider cards
    const HealthDot: React.FC<{ name: string }> = ({ name }) => {
        if (providerHealthUnavailable) {
            return <span className="w-2.5 h-2.5 bg-orange-400 rounded-full flex-shrink-0" title="Health data unavailable (API error)" />;
        }
        // Normalize to lowercase to match backend key normalization
        const health = providerHealth[name.toLowerCase()];
        if (!health) {
            return <span className="w-2.5 h-2.5 bg-gray-400 rounded-full flex-shrink-0" title="No recent call data" />;
        }
        const colors: Record<string, string> = { healthy: 'bg-green-500', degraded: 'bg-yellow-500', error: 'bg-red-500', no_data: 'bg-gray-400' };
        return <span className={`w-2.5 h-2.5 ${colors[health.status] || 'bg-gray-400'} rounded-full flex-shrink-0`} title={health.summary} />;
    };

    const normalizeProviderCapabilities = (nextConfig: any) => {
        const providers = nextConfig?.providers || {};
        const normalizedProviders: Record<string, any> = { ...providers };

        Object.entries(providers).forEach(([providerKey, providerData]) => {
            if (!providerData || typeof providerData !== 'object' || Array.isArray(providerData)) return;
            // Only auto-fill for modular providers.
            if (isFullAgentProvider(providerData, providerKey)) return;

            const caps = Array.isArray((providerData as any).capabilities) ? (providerData as any).capabilities : [];
            if (caps.length > 0) return;

            const inferred = capabilityFromKey(providerKey);
            if (!inferred) return;

            normalizedProviders[providerKey] = {
                ...providerData,
                capabilities: [inferred],
            };
        });

        return { ...nextConfig, providers: normalizedProviders };
    };

    async function writeSettings(next: any, base: any): Promise<SaveResult> {
        const normalized = normalizeProviderCapabilities(next);
        const payload = omitUnusedText(normalized, report);
        const result = await directory.write(payload, base, {preserveAgentText: payload !== normalized});
        await refetch();
        setLastSave(result);
        return result;
    }

    async function saveConfig(next: any) {
        try { await writeSettings(next, config); return true; }
        catch (err) {
            toast.error('Failed to save configuration', {description:err instanceof Error ? err.message : undefined});
            return false;
        }
    }

    const handleEditProvider = (name: string) => {
        updateEditingProvider(name);
        const providerData = { ...(config.providers?.[name] || {}) };

        // Only infer concrete type when YAML didn't specify one. Rewriting
        // a legacy `type: full` value into a name-heuristic guess silently
        // changes the implementation kind for instances with neutral keys
        // like `acme_primary` (CodeRabbit major on PR #396).
        if (!providerData.type) {
            if (isFullAgentProvider(providerData, name)) {
                const lowerName = name.toLowerCase();
                if (lowerName === 'local' || lowerName.includes('local')) providerData.type = 'local';
                else if (lowerName.includes('google') || lowerName.includes('gemini')) providerData.type = 'google_live';
                else if (lowerName.includes('elevenlabs')) providerData.type = 'elevenlabs_agent';
                else if (lowerName.includes('deepgram')) providerData.type = 'deepgram';
                else if (lowerName.includes('grok')) providerData.type = 'grok';
                else providerData.type = 'openai_realtime';
            } else {
                const lowerName = name.toLowerCase();
                if (lowerName.includes('openai')) providerData.type = 'openai';
                else if (lowerName.includes('deepgram')) providerData.type = 'deepgram';
                else if (lowerName.includes('google') || lowerName.includes('gemini')) providerData.type = 'google_live';
                else if (lowerName.includes('elevenlabs')) providerData.type = 'elevenlabs_agent';
                else if (lowerName.includes('ollama')) providerData.type = 'ollama';
                else if (lowerName.includes('local')) providerData.type = 'local';
                else if (lowerName.includes('azure')) providerData.type = 'azure';
                else providerData.type = 'other';
            }
        }

        // Legacy migration: if capabilities are missing for a modular provider, infer from suffix for UX.
        if (!isFullAgentProvider(providerData, name)) {
            const caps = Array.isArray(providerData.capabilities) ? providerData.capabilities : [];
            if (caps.length === 0) {
                const inferred = capabilityFromKey(name);
                if (inferred) {
                    providerData.capabilities = [inferred];
                }
            }
        }

        editorDocument.current = config;
        form.begin({ ...providerData, name });
        setIsNewProvider(false);
    };

    useEffect(()=>{
        if(!directory.query.data || !routeProviderKey)return;
        if(config.providers?.[routeProviderKey] && editingProviderRef.current!==routeProviderKey)handleEditProvider(routeProviderKey);
    },[routeProviderKey,directory.query.data]);

    const previousRoute=useRef(routeProviderKey);
    useEffect(()=>{
      if(previousRoute.current && !routeProviderKey) {form.begin({});updateEditingProvider(null);}
      previousRoute.current=routeProviderKey;
    },[routeProviderKey]);

    const handleAddProvider = () => {
        editorDocument.current = config;
        updateEditingProvider('new');
        form.begin({
            name: '',
            type: 'openai_realtime',
            capabilities: ['stt', 'llm', 'tts'],
            enabled: true,
            base_url: ''
        });
        setIsNewProvider(true);
    };

    const handleOpenAddProvidersModal = () => {
        setSelectedTemplates([]);
        setShowAddProvidersModal(true);
    };

    const handleAddSelectedProviders = async () => {
        if (selectedTemplates.length === 0) {
            toast.error('Please select at least one provider template.');
            return;
        }

        const current = config.providers || {};
        const nextProviders = { ...current };
        let changed = false;

        // Provider templates - added DISABLED so user must configure and enable
        const templates: Record<string, any> = {
            openai_realtime: {
                enabled: false,
                type: 'openai_realtime',
                capabilities: ['stt', 'llm', 'tts'],
                // GA defaults — OpenAI sunset the Beta Realtime API on 2026-05-12
                // and removed gpt-4o-realtime-preview-* on 2026-05-07. The
                // OpenAI Realtime model choices are generated from the verified catalog.
                api_version: 'ga',
                model: providerDefault('openai_realtime', 'model'),
                voice: 'alloy',
                input_encoding: 'ulaw',
                input_sample_rate_hz: 8000,
                target_encoding: 'mulaw',
                target_sample_rate_hz: 8000,
                output_resampler: 'inherit',
                turn_detection: { type: 'server_vad', threshold: 0.5, silence_duration_ms: 1000 }
            },
            deepgram: {
                enabled: false,
                type: 'deepgram',
                capabilities: ['stt', 'llm', 'tts'],
                // Default aligned with shipped config/ai-agent.yaml + DeepgramProviderConfig.
                // Pre-v6.5.0 the runtime hardcoded nova-3 regardless; v6.5.0 makes the listen
                // model honor config and this default preserves that effective behavior.
                model: 'nova-3',
                tts_model: providerDefault('deepgram', 'tts_model'),
                tts_version: providerDefault('deepgram', 'tts_version'),
                input_encoding: 'mulaw',
                input_sample_rate_hz: 8000,
                output_encoding: 'mulaw',
                output_sample_rate_hz: 8000,
                output_resampler: 'inherit',
            },
            google_live: {
                enabled: false,
                type: 'google_live',
                capabilities: ['stt', 'llm', 'tts'],
                api_key: '${GOOGLE_API_KEY}',
                llm_model: GOOGLE_LIVE_DEFAULT_MODEL,
                input_encoding: 'ulaw',
                input_sample_rate_hz: 8000,
                target_encoding: 'ulaw',
                target_sample_rate_hz: 8000,
                output_resampler: 'inherit',
            },
            grok: {
                enabled: false,
                type: 'grok',
                capabilities: ['stt', 'llm', 'tts'],
                api_key: '${XAI_API_KEY}',
                base_url: 'wss://api.x.ai/v1/realtime',
                model: 'grok-voice-latest',
                voice: 'eve',
                // μ-law @ 8 kHz inbound passthrough (matches Asterisk native telephony)
                input_encoding: 'ulaw',
                input_sample_rate_hz: 8000,
                provider_input_encoding: 'ulaw',
                provider_input_sample_rate_hz: 8000,
                // AVA's tested output baseline is PCM16 at 24 kHz.
                output_encoding: 'linear16',
                output_sample_rate_hz: 24000,
                target_encoding: 'ulaw',
                target_sample_rate_hz: 8000,
                output_resampler: 'inherit',
                session_warn_after_seconds: 1680,
            },
            elevenlabs_agent: {
                enabled: false,
                type: 'elevenlabs_agent',
                capabilities: ['stt', 'llm', 'tts'],
                api_key: '${ELEVENLABS_API_KEY}',
                agent_id: '${ELEVENLABS_AGENT_ID}',
                input_encoding: 'ulaw',
                input_sample_rate_hz: 8000,
                target_encoding: 'ulaw',
                target_sample_rate_hz: 8000,
                output_resampler: 'inherit'
            },
            local_modular: {
                // This adds local_stt, local_llm, local_tts
                local_stt: { type: 'local', capabilities: ['stt'], enabled: false, ws_url: '${LOCAL_WS_URL:-ws://127.0.0.1:8765}', auth_token: '${LOCAL_WS_AUTH_TOKEN:-}' },
                local_llm: { type: 'local', capabilities: ['llm'], enabled: false, auth_token: '${LOCAL_WS_AUTH_TOKEN:-}' },
                local_tts: { type: 'local', capabilities: ['tts'], enabled: false, ws_url: '${LOCAL_WS_URL:-ws://127.0.0.1:8765}', auth_token: '${LOCAL_WS_AUTH_TOKEN:-}' }
            },
            google_llm: {
                enabled: false,
                type: 'google',
                capabilities: ['llm'],
                api_key_env: 'GOOGLE_API_KEY',
                llm_base_url: 'https://generativelanguage.googleapis.com/v1',
                llm_model: providerDefault('google', 'llm_model'),
            },
            telnyx_llm: {
                enabled: false,
                type: 'telnyx',
                capabilities: ['llm'],
                chat_base_url: 'https://api.telnyx.com/v2/ai',
                api_key: '${TELNYX_API_KEY}',
                chat_model: providerDefault('telnyx', 'chat_model'),
                temperature: 0.7,
                response_timeout_sec: 30.0,
            },
            deepseek_llm: {
                enabled: false,
                type: 'openai',
                capabilities: ['llm'],
                chat_base_url: 'https://api.deepseek.com',
                api_key_env: 'DEEPSEEK_API_KEY',
                chat_model: providerDefault('deepseek', 'chat_model'),
                temperature: 0.3,
                max_tokens: 200,
                response_timeout_sec: 30.0,
            },
            azure_stt: {
                enabled: false,
                type: 'azure',
                capabilities: ['stt'],
                region: 'eastus',
                language: 'en-US',
                variant: 'realtime',
                request_timeout_sec: 15.0,
            },
            azure_tts: {
                enabled: false,
                type: 'azure',
                capabilities: ['tts'],
                region: 'eastus',
                voice_name: 'en-US-JennyNeural',
                output_format: 'riff-8khz-16bit-mono-pcm',
                target_encoding: 'mulaw',
                target_sample_rate_hz: 8000,
                output_resampler: 'inherit',
                chunk_size_ms: 20,
                request_timeout_sec: 15.0,
            }
        };

        selectedTemplates.forEach(templateKey => {
            if (templateKey === 'local_modular') {
                // Add multiple providers for local modular
                const localProviders = templates.local_modular;
                Object.entries(localProviders).forEach(([key, value]) => {
                    if (!nextProviders[key]) {
                        nextProviders[key] = value;
                        changed = true;
                    }
                });
            } else if (!nextProviders[templateKey]) {
                const template = templates[templateKey];
                if (!template) {
                    return;
                }
                nextProviders[templateKey] = templateKey === 'openai_realtime'
                    ? enforceOpenAIRealtimeGaAudioContract(template)
                    : template;
                changed = true;
            }
        });

        if (!changed) {
            toast.info('Selected providers already exist.');
            setShowAddProvidersModal(false);
            return;
        }

        await saveConfig({ ...config, providers: nextProviders });
        setShowAddProvidersModal(false);
    };

    const handleSetAsDefault = async (name: string) => {
        const newConfig = { ...config, providers:{...config.providers} };
        newConfig.default_provider = name;
        // Clear active_pipeline for full agents
        if (isFullAgentProvider(config.providers?.[name], name)) {
            newConfig.active_pipeline = null;
        }
        // Auto-enable the provider when setting as default
        if (newConfig.providers?.[name]) {
            newConfig.providers[name] = {...newConfig.providers[name],enabled:true};
        }
        await saveConfig(newConfig);
    };

    const handleReloadAIEngine = async (force: boolean = false) => {
        setRestartingEngine(true);
        try {
            // Provider changes may require new env vars - use restart to ensure they're picked up
            const response = await axios.post(`/api/system/containers/ai_engine/restart?force=${force}`);

            if (showServiceRecovery(response.data)) return;
            if (response.data.status === 'warning') {
                const confirmForce = await confirm({
                    title: 'Force Restart?',
                    description: `${response.data.message}\n\nDo you want to force restart anyway? This may disconnect active calls.`,
                    confirmText: 'Force Restart',
                    variant: 'destructive'
                });
                if (confirmForce) {
                    await handleReloadAIEngine(true);
                    return;
                }
                return;
            }

            if (response.data.status === 'degraded') {
                toast.warning('AI Engine restarted but may not be fully healthy', { description: response.data.output || 'Please verify manually' });
                return;
            }

            if (response.data.status === 'success') {
                await refetch();
                toast.success('AI Engine restarted! Changes are now active.');
            }
        } catch (error: any) {
            toast.error('Failed to restart AI Engine', { description: serviceRefusalMessage(error.response?.data?.detail, error.message) });
        } finally {
            setRestartingEngine(false);
        }
    };

    const handleDeleteProvider = async (name: string) => {
        // P1 Guard: Check if this is the default provider
        if (config.default_provider === name) {
            toast.error(`Cannot delete provider "${name}"`, { description: 'Please set a different default provider first.' });
            return;
        }

        // Check pipeline usage
        const pipelines = config.pipelines || {};
        const inUsePipelines = Object.entries(pipelines).filter(([_, p]: [string, any]) => p.stt === name || p.llm === name || p.tts === name);

        // P1 Guard: Block if used by active pipeline
        const activePipeline = config.active_pipeline;
        if (activePipeline && pipelines[activePipeline]) {
            const ap = pipelines[activePipeline] as any;
            if (ap.stt === name || ap.llm === name || ap.tts === name) {
                toast.error(`Cannot delete provider "${name}"`, {
                    description: `This provider is used by the active pipeline "${activePipeline}". Please update the active pipeline first.`
                });
                return;
            }
        }

        // P1 Guard: Check context provider overrides
        const contexts = config.contexts || {};
        const usingContexts = Object.entries(contexts)
            .filter(([_, ctx]) => (ctx as any).provider === name)
            .map(([ctxName]) => ctxName);

        // Build warning message with all impacts
        const warnings: string[] = [];
        if (inUsePipelines.length > 0) {
            warnings.push(`Used by pipelines: ${inUsePipelines.map(([n]) => n).join(', ')}`);
        }
        if (usingContexts.length > 0) {
            warnings.push(`Used by agents (provider override): ${usingContexts.join(', ')}`);
        }

        if (warnings.length > 0) {
            const warningMsg = `Provider "${name}" has the following dependencies:\n\n• ${warnings.join('\n• ')}\n\nDeleting may break calls.`;
            const confirmed = await confirm({
                title: 'Delete Provider?',
                description: warningMsg,
                confirmText: 'Delete',
                variant: 'destructive'
            });
            if (!confirmed) return;
        } else {
            const confirmed = await confirm({
                title: 'Delete Provider?',
                description: `Are you sure you want to delete provider "${name}"?`,
                confirmText: 'Delete',
                variant: 'destructive'
            });
            if (!confirmed) return;
        }

        const newProviders = { ...(config.providers || {}) };
        delete newProviders[name];
        try {
            await writeSettings({ ...config, providers: newProviders }, config);
        } catch (error) {
            setDeleteError(referenceErrorMessage(error, 'Failed to delete provider.'));
        }
    };

    const handleToggleProvider = async (name: string, providerData: any, newEnabled: boolean) => {
        // P1 Guard: Warn/block disabling a provider used by active pipeline
        if (!newEnabled) {
            const pipelines = config.pipelines || {};
            const activePipeline = config.active_pipeline;

            if (activePipeline && pipelines[activePipeline]) {
                const ap = pipelines[activePipeline] as any;
                if (ap.stt === name || ap.llm === name || ap.tts === name) {
                    const role = ap.stt === name ? 'STT' : ap.llm === name ? 'LLM' : 'TTS';
                    toast.error(`Cannot disable provider "${name}"`, { description: `It is the ${role} provider for the active pipeline "${activePipeline}". Please update the active pipeline first.` });
                    return;
                }
            }

            // Check if it's the default provider
            if (config.default_provider === name) {
                toast.error(`Cannot disable provider "${name}"`, { description: 'Please set a different default provider first.' });
                return;
            }
        }

        const newProviders = { ...config.providers };
        newProviders[name] = { ...providerData, enabled: newEnabled };
        try {
            await writeSettings({ ...config, providers: newProviders }, config);
        } catch (error) {
            setDeleteError(referenceErrorMessage(error, 'Failed to delete provider.'));
        }
    };

    async function handleSaveProvider(): Promise<SaveResult> {
        if(routeProviderKey && !config.providers?.[routeProviderKey])throw new Error('Provider no longer exists. Refresh the provider list.');
        if (!providerForm.name) {
            toast.error('Provider name is required.');
            throw new Error('Provider name is required.');
        }

        const isFull = isFullAgentProvider(providerForm);
        let fullAgentKind: string | null = null;
        let finalName = (providerForm.name || '').toLowerCase();
        let capabilities = Array.isArray(providerForm.capabilities) ? providerForm.capabilities : [];

        if (!isFull) {
            // Capabilities are authoritative when present. If missing, infer from suffix for existing legacy configs
            // and persist to YAML. New modular providers must select a capability explicitly.
            let cap: Capability | null = (capabilities.length === 1) ? (capabilities[0] as Capability) : null;
            const inferred = capabilityFromKey(finalName);

            if (!cap) {
                if (!isNewProvider && inferred) {
                    cap = inferred;
                    capabilities = [cap];
                } else {
                    toast.error('Capability is required for modular providers. Select STT, LLM, or TTS.');
                    throw new Error('Capability is required for modular providers. Select STT, LLM, or TTS.');
                }
            }

            finalName = ensureModularKey(stripModularSuffix(finalName), cap);
            capabilities = [cap];
        } else {
            // Resolve the concrete full-agent kind the way the engine does, so a
            // canonical legacy entry (e.g. google_live: { type: full }) validates
            // and saves without forcing a type change. #436
            const fullAgentKey = isNewProvider ? finalName : (editingProvider || '');
            fullAgentKind = getEffectiveFullAgentKind(providerForm, fullAgentKey);
            if (!fullAgentKind || !FULL_AGENT_TYPES.includes(fullAgentKind)) {
                toast.error('Select a full-agent provider type.');
                throw new Error('Select a full-agent provider type.');
            }
            if (fullAgentKind !== 'local') {
                const recoveryError = connectionRecoveryError(providerForm);
                if (recoveryError) {
                    toast.error(recoveryError);
                    throw new Error(recoveryError);
                }
            }
            capabilities = ['stt', 'llm', 'tts'];
        }

        const providerKey = isNewProvider ? finalName : editingProvider;
        if (!providerKey) throw new Error('Choose a provider.');

        const newConfig = { ...config, providers: { ...config.providers } };

        if ((isNewProvider || editingProvider !== finalName) && newConfig.providers[finalName]) {
            toast.error(`Provider "${finalName}" already exists.`);
            throw new Error(`Provider "${finalName}" already exists.`);
        }
        if (!isNewProvider && editingProvider !== finalName) {
            toast.error('Provider keys are immutable. Clone the provider to create a new key.');
            throw new Error('Provider keys are immutable. Clone the provider to create a new key.');
        }
        if (isNewProvider && newConfig.pipelines?.[finalName]) {
            toast.error(`Provider "${finalName}" collides with an existing pipeline name.`);
            throw new Error(`Provider "${finalName}" collides with an existing pipeline name.`);
        }
        if (isNewProvider && String(providerForm.type || '').toLowerCase() === 'local') {
            // Match both `type: local` AND the legacy `type: full` shape
            // (where the YAML key was `local` but type defaulted to `full`),
            // so a second local full-agent can't slip in undetected
            // (CodeRabbit on PR #396).
            const hasLocal = Object.entries(newConfig.providers || {}).some(([key, value]: [string, any]) => {
                if (key === finalName) return false;
                const t = String(value?.type || key).toLowerCase();
                return t === 'local' || (t === 'full' && key.toLowerCase() === 'local');
            });
            if (hasLocal) {
                toast.error('Only one local full-agent provider can be configured.');
                throw new Error('Only one local full-agent provider can be configured.');
            }
        }

        const existingData = !isNewProvider && editingProvider ? (config.providers?.[editingProvider] || {}) : {};
        let providerData = { ...existingData, ...providerForm, name: finalName, capabilities };
        for (const field of deletedProviderFieldsRef.current) {
            delete providerData[field];
        }
        if (fullAgentKind === 'openai_realtime') {
            // Normalize again at the persistence boundary. Async form updates
            // (for example credential operations) can otherwise reintroduce a
            // stale Beta audio pair after the operator switches to GA.
            providerData = enforceOpenAIRealtimeGaAudioContract(providerData);
        }
        if (fullAgentKind === 'grok') {
            try {
                Object.assign(providerData, grokSpeechSettingsForSave(providerData));
            } catch (error) {
                toast.error(error instanceof Error ? error.message : 'Invalid Grok speech settings.');
                throw new Error(error instanceof Error ? error.message : 'Invalid Grok speech settings.');
            }
        }
        if (fullAgentKind === 'deepgram') {
            const listenModel = String(providerData.model || 'nova-3').trim().toLowerCase();
            if (listenModel === 'nova-3' || listenModel === 'nova-2-phonecall') {
                // The engine derives the Voice Agent API version from the listen
                // model and ignores these values for Nova. Remove stale Flux-only
                // state at the persistence boundary so a Flux -> Nova switch is
                // represented truthfully in YAML and cannot affect future readers.
                // Preserve unrecognized/private models verbatim: their custom
                // provider contracts may use similarly named fields.
                for (const field of [
                    'version',
                    'eot_threshold',
                    'eager_eot_threshold',
                    'keyterms',
                ]) {
                    delete providerData[field];
                }
            }
        }

        // Telnyx LLM defaults: ensure the values shown in the form are actually persisted to YAML.
        // Without this, the form may display placeholders while the YAML remains unset, causing ai_engine
        // to fall back to its internal defaults (which can differ across releases).
        try {
            const providerType = String(providerData.type || '').toLowerCase();
            const isTelnyx = providerType === 'telnyx' || providerType === 'telenyx' || finalName.includes('telnyx') || finalName.includes('telenyx');
            const isLLMOnly = Array.isArray(providerData.capabilities) && providerData.capabilities.length === 1 && providerData.capabilities[0] === 'llm';
            if (isTelnyx && isLLMOnly) {
                if (!providerData.chat_base_url) providerData.chat_base_url = 'https://api.telnyx.com/v2/ai';
                if (!providerData.chat_model) providerData.chat_model = providerDefault('telnyx', 'chat_model');
                if (providerData.temperature === undefined || providerData.temperature === null) providerData.temperature = 0.7;
                if (!providerData.response_timeout_sec) providerData.response_timeout_sec = 30.0;
            }
        } catch {
            // Non-blocking defaults
        }

        if (!isFull && providerData.capabilities.length !== 1) {
            toast.error('Modular providers must have exactly one capability.');
            throw new Error('Modular providers must have exactly one capability.');
        }

        if (!isFull && !providerData.capabilities[0]) {
            toast.error('Capability is required for modular providers.');
            throw new Error('Capability is required for modular providers.');
        }

        if (!isFull) {
            const cap = providerData.capabilities[0];
            providerData.name = ensureModularKey(stripModularSuffix(providerData.name), cap);
        }

        if (!isNewProvider && editingProvider && editingProvider !== finalName) {
            delete newConfig.providers[editingProvider];
            if (newConfig.pipelines) {
                Object.entries(newConfig.pipelines).forEach(([pipelineName, pipeline]: [string, any]) => {
                    const updated = { ...pipeline };
                    let changed = false;
                    (['stt', 'llm', 'tts'] as const).forEach(role => {
                        if (updated[role] === editingProvider) {
                            updated[role] = finalName;
                            changed = true;
                        }
                    });
                    if (changed) newConfig.pipelines[pipelineName] = updated;
                });
            }
        }

        if (isNewProvider) {
            delete providerData.greeting;
            delete providerData.instructions;
            delete providerData.prompt;
        }
        newConfig.providers[finalName] = providerData;

        try {
            const result = await writeSettings(newConfig,editorDocument.current);
            if(routeProviderKey && !isNewProvider) {
                editorDocument.current=newConfig;
            } else updateEditingProvider(null);
            return result;
        } catch (err) {
            const message = referenceErrorMessage(err, 'Failed to save configuration');
            toast.error('Failed to save configuration', {description:message});
            throw new Error(message);
        }
    }

    const handleTestConnection = async (name: string, providerData: any) => {
        const requestId = (testRequestRef.current.get(name) || 0) + 1;
        testRequestRef.current.set(name, requestId);
        const fingerprint = testFingerprint(providerData);
        const submittedEditor = editingProviderRef.current;
        const editorGeneration = editorGenerationRef.current;
        const isCurrent = () => {
            if (testRequestRef.current.get(name) !== requestId) return false;
            if (submittedEditor && (editingProviderRef.current !== submittedEditor || editorGenerationRef.current !== editorGeneration)) return false;
            const current = submittedEditor ? providerFormRef.current : configRef.current.providers?.[name];
            return testFingerprint(current) === fingerprint;
        };
        setTestingProviders(prev => new Set(prev).add(name));
        setTestResults(prev => ({ ...prev, [name]: undefined }));
        try {
            const response = await axios.post('/api/config/providers/test', { name, config: providerData });
            if (isCurrent()) {
                setTestResults(prev => ({
                    ...prev,
                    [name]: {
                        success: response.data.success === true,
                        message: response.data.message || 'Provider returned no test details',
                        fingerprint,
                    },
                }));
            }
        } catch (err: any) {
            if (isCurrent()) {
                setTestResults(prev => ({
                    ...prev,
                    [name]: { success: false, message: testErrorMessage(err), fingerprint },
                }));
            }
        } finally {
            if (testRequestRef.current.get(name) === requestId) {
                setTestingProviders(prev => {
                    const pending = new Set(prev);
                    pending.delete(name);
                    return pending;
                });
            }
        }
    };

    const handleSetModularCapability = (cap: Capability) => {
        const rawName = (providerForm.name || '').toLowerCase();
        if (!rawName.trim()) {
            toast.error('Please enter a provider name before selecting a capability.');
            return;
        }
        const normalizedName = ensureModularKey(stripModularSuffix(rawName), cap);
        setProviderForm({ ...providerForm, name: normalizedName, capabilities: [cap] });
    };

    const editorGeneration = editorGenerationRef.current;
    const renderProviderForm = () => {
        // Functional setState so async callbacks (e.g. credential uploads
        // resolving after the user has edited other fields) don't merge against
        // a stale `providerForm` captured at render time.
        //
        // Delete semantics: a key set to `undefined` in `newValues` is treated
        // as "remove this key from the form state" and retained as a tombstone
        // until Save. This is how the credential card signals deletion of
        // `api_key_file` / `agent_id_file` / `credentials_path` after the user
        // clicks Delete — without the tombstone, merging with the persisted
        // provider would restore the stale path to the file that was removed.
        // (Reported in PR #395 review.)
        const updateForm = (newValues: any) =>
            setProviderForm((prev: any) => {
                const next: any = { ...prev };
                for (const [k, v] of Object.entries(newValues)) {
                    if (v === undefined) {
                        delete next[k];
                        deletedProviderFieldsRef.current.add(k);
                    } else {
                        next[k] = v;
                        deletedProviderFieldsRef.current.delete(k);
                    }
                }
                return next;
            });

        // Check provider name for specific forms, fallback to type
        const providerName = (providerForm.name || '').toLowerCase();

        // --- MODULAR GUARD ---
        // Modular providers (single capability) always use GenericProviderForm,
        // which handles subtype selection (OpenAI-compatible, Ollama, etc.)
        // This prevents modular type=openai from routing to the full OpenAI agent form.
        const caps = providerForm.capabilities || [];
        const isModular = Array.isArray(caps) && caps.length === 1;
        if (isModular) {
            return <GenericProviderForm config={providerForm} onChange={updateForm} isNew={isNewProvider} />;
        }

        // Match the save path for named Grok instances, including keys such as sales_realtime.
        const credKey = isNewProvider ? undefined : (editingProvider || undefined);
        if (getEffectiveFullAgentKind(providerForm, providerName) === 'grok') {
            return <GrokProviderForm config={providerForm} onChange={updateForm} providerKey={credKey}
                baseConfig={providerName === 'grok' ? undefined : config.providers?.grok} />;
        }

        // Local provider (including full agent mode) uses LocalProviderForm
        if (providerForm.type === 'local' || providerName === 'local' || providerName.includes('local')) {
            return <LocalProviderForm config={providerForm} onChange={updateForm} />;
        }

        // Check by provider NAME first (for full agents that have type='full')
        // This ensures Deepgram, Google Live, etc. use their specific forms
        // Per-instance credentials require a saved YAML entry; pass `editingProvider`
        // when editing an existing provider, undefined for unsaved new ones.
        if (providerName === 'deepgram' || providerName.includes('deepgram')) {
            return <DeepgramProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
        }
        if (providerName === 'google_live' || providerName.includes('google') || providerName.includes('gemini')) {
            return <GoogleLiveProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
        }
        if (providerName.includes('azure')) {
            return <AzureProviderForm config={providerForm} onChange={updateForm} />;
        }
        if (providerName === 'openai_realtime' || providerName.includes('realtime')) {
            return <OpenAIRealtimeProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
        }
        if (providerName.includes('elevenlabs')) {
            return <ElevenLabsProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
        }
        if (providerName.includes('telnyx') || providerName.includes('telenyx')) {
            return <TelnyxProviderForm config={providerForm} onChange={updateForm} />;
        }

        // Fall back to type-based selection (for full agents only at this point)
        switch (providerForm.type) {
            case 'openai_realtime':
                return <OpenAIRealtimeProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
            case 'deepgram':
                return <DeepgramProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
            case 'google_live':
                return <GoogleLiveProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
            case 'openai':
                return <OpenAIProviderForm config={providerForm} onChange={updateForm} />;
            case 'elevenlabs_agent':
            case 'elevenlabs':
                return <ElevenLabsProviderForm config={providerForm} onChange={updateForm} providerKey={credKey} />;
            case 'ollama':
                return <OllamaProviderForm config={providerForm} onChange={updateForm} />;
            case 'telnyx':
            case 'telenyx':
                return <TelnyxProviderForm config={providerForm} onChange={updateForm} />;
            case 'azure':
                return <AzureProviderForm config={providerForm} onChange={updateForm} />;
            default:
                return <GenericProviderForm config={providerForm} onChange={updateForm} isNew={isNewProvider} />;
        }
    };

    const entries=Object.entries(config.providers||{}) as [string,any][];
    const scopedEntries=entries.filter(([key,p])=>isFullAgentProvider(p,key)===(activeTab==='full'));
    const shownEntries=scopedEntries.filter(([key,p])=>{
      const kind=isFullAgentProvider(p,key)?'full':(p.capabilities?.[0]||capabilityFromKey(key));
      const status=providerHealth[key.toLowerCase()]?.status;
      return (typeFilter==='all'||kind===typeFilter) && (statusFilter==='all'||statusFilter==='enabled'&&p.enabled!==false||statusFilter==='disabled'&&p.enabled===false||statusFilter==='failing'&&(status==='error'||status==='degraded')||statusFilter==='attention'&&(status==='error'||status==='degraded'||!Object.values(config.contexts||{}).some((a:any)=>a.provider===key)&&activeTab==='full'));
    });
    if (directory.query.loading) return <Skeleton label="Loading configuration…"/>;
    if (!directory.query.data) return <div role="alert" className="p-6">Could not load configuration. <button onClick={()=>void directory.query.refetch()}>Retry</button></div>;
    if (yamlError) {
        return (
            <div className="space-y-4 p-6">
            <YamlErrorBanner error={yamlError} />
                <div className="flex items-center justify-between rounded-md border border-red-500/30 bg-red-500/10 p-4 text-red-700 dark:text-red-400">
                    <div className="flex items-center">
                        <AlertCircle className="mr-2 h-5 w-5" />
                        Provider editing is disabled while `config/ai-agent.yaml` has YAML errors. Fix the YAML and reload.
                    </div>
                    <button
                        onClick={() => void directory.query.refetch()}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-red-500 text-white hover:bg-red-600 font-medium"
                    >
                        Reload
                    </button>
                </div>
            </div>
        );
    }

    if(routeProviderKey && !config.providers?.[routeProviderKey])return <div role="alert" className="space-y-4"><p>Provider not found. It may have been deleted.</p><Button onClick={()=>void closeEditor()}>Back to Providers</Button></div>;

    return (
        <fieldset className="min-w-0 space-y-6" disabled={directory.writing || form.saving}>
                <Modal isOpen={deleteError !== null} onClose={() => setDeleteError(null)} title="Cannot delete provider"
                footer={<Button onClick={() => setDeleteError(null)}>Close</Button>}>
                <p role="alert">{deleteError}</p>
            </Modal>
            {restartRequired && (
                <div className="bg-orange-500/15 border-orange-500/30 border text-yellow-800 dark:text-yellow-500 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        Provider configuration changes require an AI Engine restart to take effect.
                    </div>
                    <button
                        onClick={() => handleReloadAIEngine(false)}
                        disabled={restartingEngine}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-orange-500 text-white hover:bg-orange-600 font-medium disabled:opacity-50"
                    >
                        {restartingEngine ? (
                            <Loader2 className="w-3 h-3 mr-1.5 animate-spin" />
                        ) : (
                            <RefreshCw className="w-3 h-3 mr-1.5" />
                        )}
                        {restartingEngine ? 'Restarting...' : 'Restart AI Engine'}
                    </button>
                </div>
            )}

            {error && (
                <div role="alert" className="bg-red-500/15 border border-red-500/30 text-red-700 dark:text-red-400 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        {error}
                    </div>
                    <button
                        onClick={() => void directory.query.refetch()}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-red-500 text-white hover:bg-red-600 font-medium"
                    >
                        Reload
                    </button>
                </div>
            )}

            {!routeProviderKey && <div className="space-y-6">
            <AudioEnvironmentOverrideWarning />

            <PageHeader title="Providers" description={`${entries.length} providers · ${entries.filter(([,p])=>p.enabled!==false).length} enabled · ${healthChecked&&!providerHealthUnavailable?`Health checked ${Math.max(0,Math.floor((clock-healthChecked)/1000))}s ago`:'Health unavailable'} · ${providerHealthUnavailable?'Unknown':entries.filter(([key])=>['error','degraded'].includes(providerHealth[key.toLowerCase()]?.status)).length} failing`}
                actions={<div className="flex flex-wrap gap-2"><ConnectionSettings kind="providers" providers={config.providers} buttonLabel="Manage API keys"/><Button variant="secondary" onClick={()=>setAssistantDocument(config)}>Ask AVA settings</Button>
                    <button
                        onClick={handleOpenAddProvidersModal}
                        className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-4 py-2"
                    >
                        <Wand2 className="w-4 h-4 mr-2" />
                        Add Provider Templates
                    </button>
                    <button
                        onClick={handleAddProvider}
                        className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
                    >
                        <Plus className="w-4 h-4 mr-2" />
                        Add Provider
                    </button>
                </div>}/>
            {!editingProvider && !assistantDocument && lastSave && <SaveBar receiptOnly dirty={false} saving={false} lastResult={lastSave} onSave={()=>{}} onReset={()=>{}}/>}

            <TabStrip tabs={[{id:'full',label:'Full agents'},{id:'modular',label:'Modular providers'}]}/>
            <div className="flex flex-wrap items-center gap-2"><Field className="flex items-center gap-2 text-sm" label="Period" help="Call and latency totals use this period. Today starts at midnight UTC. Health always describes the last 24 hours."><Select aria-label="Period" value={period} onChange={event=>setPeriod(event.target.value)}><option value="all">All</option><option value="today">Today</option><option value="7d">7d</option><option value="30d">30d</option></Select></Field></div>
            <ProviderOverview tab={activeTab} entries={scopedEntries} config={config} health={providerHealth} healthUnavailable={providerHealthUnavailable} summary={summary} summaryUnavailable={summaryUnavailable} cost={cost} costUnavailable={costUnavailable} onAttention={()=>setStatusFilter('attention')}/>
            <div className="flex flex-wrap items-center gap-3">
             <Field className="flex items-center gap-2 text-sm" label="Type" help="Filter the selected tab by full agents or component capability."><Select aria-label="Type" value={typeFilter} onChange={event=>setTypeFilter(event.target.value)}><option value="all">All</option><option value="full">Full agents</option><option value="stt">STT</option><option value="llm">LLM</option><option value="tts">TTS</option></Select></Field>
             <Field className="flex items-center gap-2 text-sm" label="Status" help="Enabled and disabled come from configuration. Failing includes degraded and error health in the last 24 hours."><Select aria-label="Status" value={statusFilter} onChange={event=>setStatusFilter(event.target.value)}><option value="all">All</option><option value="enabled">Enabled</option><option value="failing">Failing</option><option value="disabled">Disabled</option><option value="attention">Needs attention</option></Select></Field>
             <span className="text-sm text-muted-foreground">{shownEntries.length} providers<HelpTooltip content="Providers matching the current tab and filters."/></span>
            </div>
            {assistantDocument && <AssistantSettings onClose={()=>setAssistantDocument(null)} onSave={async selection=>{
                const next = {...assistantDocument, operator_assistant: {...assistantDocument.operator_assistant, ...selection}};
                const result = await directory.write(next, assistantDocument, {preserveLegacyPipelineTools:true});
                // This editor can save again without closing. Advance only after the checked write succeeds.
                setAssistantDocument(next);
                await refetch();
                setLastSave(result);
                return result;
            }}/>}

            {activeTab==='full' && <ConfigSection title="Full Agents" description="End-to-end agents (STT+LLM+TTS) that bypass pipelines.">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {shownEntries.filter(([name, p]) => isFullAgentProvider(p, name)).map(([name, providerData]: [string, any]) => (
                        <ConfigCard key={name} className="group relative hover:border-primary/50 transition-colors">
                            {/* Row 1: Provider info */}
                            <div className="flex items-start gap-3">
                                <div className={`p-2 rounded-md flex-shrink-0 ${providerData.enabled !== false ? 'bg-secondary' : 'bg-muted'}`}>
                                    <Server className={`w-5 h-5 ${providerData.enabled !== false ? 'text-primary' : 'text-muted-foreground'}`} />
                                </div>
                                <div className="min-w-0 flex-1">
                                    <div className="flex items-center gap-2 flex-wrap">
                                        <h4 className={`font-semibold text-lg truncate ${providerData.enabled === false ? 'text-muted-foreground' : ''}`}>{providerLabel(name, providerData)}</h4>
                                        {config.default_provider === name && (
                                            <span className="text-xs bg-green-500/10 text-green-600 dark:text-green-400 px-2 py-0.5 rounded-full flex items-center gap-1 flex-shrink-0">
                                                <span className="w-1.5 h-1.5 bg-green-500 rounded-full"></span>
                                                Default
                                            </span>
                                        )}
                                        {providerData.enabled === false && (
                                            <span className="text-xs bg-muted text-muted-foreground px-2 py-0.5 rounded flex-shrink-0">Disabled</span>
                                        )}
                                        <HealthDot name={name} /><span className="inline-flex items-center gap-1 text-xs text-muted-foreground"><button type="button" className="rounded-full border px-2 py-0.5" disabled={providerHealthUnavailable} onClick={()=>setStatusFilter(['error','degraded'].includes(providerHealth[name.toLowerCase()]?.status)?'failing':'all')}>{providerHealthUnavailable?'Health unavailable':providerHealth[name.toLowerCase()]?.status||'No recent calls'}</button><HelpTooltip content={providerHealth[name.toLowerCase()]?.summary||'Based on calls in the last 24 hours. No recent calls means AVA has no evidence yet.'}/></span>
                                    </div>
                                    <div className="text-xs text-muted-foreground mt-0.5">
                                        {name} · {providerData.type || name}{providerData.customer ? ` · ${providerData.customer}` : ''}
                                    </div>
                                    <div className="flex flex-wrap gap-1.5 mt-1.5">
                                        {(() => {
                                            // For local provider, show live-loaded model from health endpoint
                                            const isLocal = name === 'local' || (providerData.type === 'local') || (providerData.type === 'full' && name.includes('local'));
                                            if (isLocal && localAIStatus) {
                                                const llmName = localAIStatus.models?.llm?.path?.split('/').pop() || null;
                                                const sttName = localAIStatus.stt_backend || null;
                                                const ttsName = localAIStatus.tts_backend || null;
                                                const parts: string[] = [];
                                                if (sttName) parts.push(`STT: ${sttName.charAt(0).toUpperCase() + sttName.slice(1)}`);
                                                if (llmName) parts.push(llmName);
                                                if (ttsName) parts.push(`TTS: ${ttsName.charAt(0).toUpperCase() + ttsName.slice(1)}`);
                                                if (parts.length > 0) {
                                                    return parts.map((label) => (
                                                        <span key={label} className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-foreground">
                                                            {label}
                                                        </span>
                                                    ));
                                                }
                                            }
                                            // Fallback: show static YAML fields for non-local providers
                                            return (
                                                <>
                                                    {providerData.model && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-foreground">
                                                            {providerData.model}
                                                        </span>
                                                    )}
                                                    {providerData.voice && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-muted-foreground">
                                                            {providerData.voice}
                                                        </span>
                                                    )}
                                                    {providerData.tts_model && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-muted-foreground">
                                                            {providerData.tts_model}
                                                        </span>
                                                    )}
                                                    {providerData.llm_model && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-muted-foreground">
                                                            {providerData.llm_model}
                                                        </span>
                                                    )}
                                                    {providerData.tts_voice_name && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-muted-foreground">
                                                            {providerData.tts_voice_name}
                                                        </span>
                                                    )}
                                                    {providerData.model_id && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-foreground">
                                                            {providerData.model_id}
                                                        </span>
                                                    )}
                                                    {providerData.voice_id && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-muted-foreground" title={providerData.voice_id}>
                                                            {providerData.voice_id.length > 15 ? `${providerData.voice_id.substring(0, 15)}...` : providerData.voice_id}
                                                        </span>
                                                    )}
                                                    {providerData.agent_id && !providerData.agent_id.startsWith('${') && (
                                                        <span className="inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors text-muted-foreground" title={providerData.agent_id}>
                                                            {providerData.agent_id.length > 20 ? `${providerData.agent_id.substring(0, 20)}...` : providerData.agent_id}
                                                        </span>
                                                    )}
                                                </>
                                            );
                                        })()}
                                    </div>
                                </div>
                            </div>
                            {/* Row 2: Actions */}
                            <div className="flex items-center justify-between mt-3 pt-3 border-t border-border/50">
                                <div className="flex items-center gap-2">
                                    <Field className="relative inline-flex items-center cursor-pointer" label={<></>} help="Enable this provider for new calls. Existing calls continue with their current settings."><TextInput
                                            type="checkbox"
                                            className="sr-only peer"
                                            checked={providerData.enabled !== false}
                                            onChange={(e) => handleToggleProvider(name, providerData, e.target.checked)}
                                        /><div className="w-9 h-5 bg-input peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-ring rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-background after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-primary"></div></Field>
                                    <span className="text-xs text-muted-foreground">{providerData.enabled !== false ? 'Enabled' : 'Disabled'}</span>
                                </div>
                                <div className="flex items-center gap-1">

                                    <button
                                        onClick={() => handleTestConnection(name, providerData)}
                                        disabled={testingProviders.has(name)}
                                        className="p-1.5 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground disabled:opacity-50 transition-colors"
                                        aria-label={`Test connection for ${name}`}
                                        title={`Test connection for ${name}`}
                                    >
                                        {testingProviders.has(name) ? (
                                            <Loader2 className="w-4 h-4 animate-spin" />
                                        ) : getTestResult(name, providerData)?.success ? (
                                            <CheckCircle2 className="w-4 h-4 text-green-500" />
                                        ) : getTestResult(name, providerData)?.success === false ? (
                                            <AlertCircle className="w-4 h-4 text-destructive" />
                                        ) : (
                                            <Server className="w-4 h-4" />
                                        )}
                                    </button>
                                    <button
                                        onClick={() => navigate(`/providers/${encodeURIComponent(name)}`)}
                                        className="p-1.5 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground transition-colors"
                                        aria-label={`Settings for ${name}`}
                                        title={`Settings for ${name}`}
                                    >
                                        <Settings className="w-4 h-4" />
                                    </button>
                                    <details className="relative"><summary aria-label={`More actions for ${name}`} className="cursor-pointer list-none rounded-md px-2 py-1 hover:bg-accent">⋯</summary><div className="absolute right-0 z-10 flex min-w-40 flex-col gap-2 rounded-md border bg-card p-2 shadow-md">{config.default_provider !== name && (
                                        <button
                                            onClick={() => handleSetAsDefault(name)}
                                            className="p-1.5 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground transition-colors"
                                            aria-label={`Set as default for ${name}`}
                                            title={`Set as default for ${name}`}
                                        >
                                            <Star className="w-4 h-4" />
                                        </button>
                                    )}<button
                                        onClick={() => handleDeleteProvider(name)}
                                        className="p-1.5 hover:bg-destructive/10 rounded-md text-destructive transition-colors"
                                        aria-label={`Delete provider ${name}`}
                                        title={`Delete provider ${name}`}
                                    >
                                        <Trash2 className="w-4 h-4" />
                                    </button><HelpTooltip content="Set a full agent as the default, or delete a provider that is no longer used."/></div></details>
                                </div>
                            </div>
                            {getTestResult(name, providerData) && (
                                <div className={`mt-2 p-2 rounded text-xs ${getTestResult(name, providerData)?.success
                                    ? 'bg-green-500/10 text-green-600 dark:text-green-400'
                                    : 'bg-red-500/10 text-red-700 dark:text-red-400'
                                    }`}>
                                    {getTestResult(name, providerData)?.message}
                                </div>
                            )}
                        </ConfigCard>
                    ))}
                    {shownEntries.filter(([name, p]) => isFullAgentProvider(p, name)).length === 0 && (
                        <div className="col-span-full p-8 border border-dashed rounded-lg text-center text-muted-foreground">
                            No full agents configured. Click "Add Provider" to get started.
                        </div>
                    )}
                </div>
            </ConfigSection>}

            {activeTab==='modular' && <ConfigSection title="Modular Providers" description="Providers you can mix in pipelines (STT/LLM/TTS) based on their capabilities.">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {shownEntries.filter(([name, p]) => !isFullAgentProvider(p, name)).map(([name, providerData]: [string, any]) => (
                        <ConfigCard key={name} className="group relative hover:border-primary/50 transition-colors">
                            {/* Row 1: Provider info */}
                            <div className="flex items-start gap-3">
                                <div className={`p-2 rounded-md flex-shrink-0 ${providerData.enabled !== false ? 'bg-secondary' : 'bg-muted'}`}>
                                    <Server className={`w-5 h-5 ${providerData.enabled !== false ? 'text-primary' : 'text-muted-foreground'}`} />
                                </div>
                                <div className="min-w-0 flex-1">
                                    <div className="flex items-center gap-2 flex-wrap">
                                        <h4 className={`font-semibold text-lg truncate ${providerData.enabled === false ? 'text-muted-foreground' : ''}`}>{name}</h4>
                                        {providerData.enabled === false && (
                                            <span className="text-xs bg-muted text-muted-foreground px-2 py-0.5 rounded flex-shrink-0">Disabled</span>
                                        )}
                                        <HealthDot name={name} /><span className="inline-flex items-center gap-1 text-xs text-muted-foreground"><button type="button" className="rounded-full border px-2 py-0.5" disabled={providerHealthUnavailable} onClick={()=>setStatusFilter(['error','degraded'].includes(providerHealth[name.toLowerCase()]?.status)?'failing':'all')}>{providerHealthUnavailable?'Health unavailable':providerHealth[name.toLowerCase()]?.status||'No recent calls'}</button><HelpTooltip content={providerHealth[name.toLowerCase()]?.summary||'Based on calls in the last 24 hours. No recent calls means AVA has no evidence yet.'}/></span>
                                    </div>
                                    <div className="flex flex-wrap gap-1.5 mt-1.5">
                                        {(providerData.capabilities || []).map((cap: string) => (
                                            <span key={cap} className="inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-semibold text-muted-foreground">
                                                {cap.toUpperCase()}
                                            </span>
                                        ))}
                                    </div>
                                </div>
                            </div>
                            {/* Row 2: Actions */}
                            <div className="flex items-center justify-between mt-3 pt-3 border-t border-border/50">
                                <div className="flex items-center gap-2">
                                    <Field className="relative inline-flex items-center cursor-pointer" label={<></>} help="Enable this provider for new calls. Existing calls continue with their current settings."><TextInput
                                            type="checkbox"
                                            className="sr-only peer"
                                            checked={providerData.enabled !== false}
                                            onChange={(e) => handleToggleProvider(name, providerData, e.target.checked)}
                                        /><div className="w-9 h-5 bg-input peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-ring rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-background after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-primary"></div></Field>
                                    <span className="text-xs text-muted-foreground">{providerData.enabled !== false ? 'Enabled' : 'Disabled'}</span>
                                </div>
                                <div className="flex items-center gap-1">
                                    <button
                                        onClick={() => handleTestConnection(name, providerData)}
                                        disabled={testingProviders.has(name)}
                                        className="p-1.5 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground disabled:opacity-50 transition-colors"
                                        aria-label={`Test connection for ${name}`}
                                        title={`Test connection for ${name}`}
                                    >
                                        {testingProviders.has(name) ? (
                                            <Loader2 className="w-4 h-4 animate-spin" />
                                        ) : getTestResult(name, providerData)?.success ? (
                                            <CheckCircle2 className="w-4 h-4 text-green-500" />
                                        ) : getTestResult(name, providerData)?.success === false ? (
                                            <AlertCircle className="w-4 h-4 text-destructive" />
                                        ) : (
                                            <Server className="w-4 h-4" />
                                        )}
                                    </button>
                                    <button
                                        onClick={() => navigate(`/providers/${encodeURIComponent(name)}`)}
                                        className="p-1.5 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground transition-colors"
                                        aria-label={`Settings for ${name}`}
                                        title={`Settings for ${name}`}
                                    >
                                        <Settings className="w-4 h-4" />
                                    </button>
                                    <details className="relative"><summary aria-label={`More actions for ${name}`} className="cursor-pointer list-none rounded-md px-2 py-1 hover:bg-accent">⋯</summary><div className="absolute right-0 z-10 flex min-w-40 flex-col gap-2 rounded-md border bg-card p-2 shadow-md"><button
                                        onClick={() => handleDeleteProvider(name)}
                                        className="p-1.5 hover:bg-destructive/10 rounded-md text-destructive transition-colors"
                                        aria-label={`Delete provider ${name}`}
                                        title={`Delete provider ${name}`}
                                    >
                                        <Trash2 className="w-4 h-4" />
                                    </button><HelpTooltip content="Set a full agent as the default, or delete a provider that is no longer used."/></div></details>
                                </div>
                            </div>
                            {getTestResult(name, providerData) && (
                                <div className={`mt-2 p-2 rounded text-xs ${getTestResult(name, providerData)?.success
                                    ? 'bg-green-500/10 text-green-600 dark:text-green-400'
                                    : 'bg-red-500/10 text-red-700 dark:text-red-400'
                                    }`}>
                                    {getTestResult(name, providerData)?.message}
                                </div>
                            )}
                        </ConfigCard>
                    ))}
                    {shownEntries.filter(([name, p]) => !isFullAgentProvider(p, name)).length === 0 && (
                        <div className="col-span-full p-8 border border-dashed rounded-lg text-center text-muted-foreground">
                            No composable providers configured. Click "Add Provider" to get started.
                        </div>
                    )}
                </div>
            </ConfigSection>}

            </div>}
            <ProviderEditor
                backTo={`/providers?tab=${isFullAgentProvider(config.providers?.[editingProvider||''],editingProvider||'')?'full':'modular'}`} page={!!routeProviderKey} name={providerLabel(editingProvider||'',providerForm)} pills={<><span className="rounded bg-muted px-2 py-1 text-xs">{providerForm.type||'Provider'}</span>{config.default_provider===editingProvider&&<span className="rounded bg-muted px-2 py-1 text-xs">Default</span>}</>}
                isOpen={!!editingProvider}
                headerActions={isNewProvider ? <div className="flex flex-wrap items-center gap-2">
                    {form.error instanceof Error && <p role="alert">{form.error.message}</p>}
                    <Button loading={form.saving} onClick={()=>void form.save()}>Create provider</Button>
                </div> : <SaveBar dirty={form.dirty} saving={form.saving} lastResult={form.lastResult} error={form.error}
                    onReset={()=>{deletedProviderFieldsRef.current.clear();form.reset();}} onSave={()=>{void form.save();}}/>}
                busy={form.saving}
                onClose={()=>void closeEditor()}
                title={isNewProvider ? 'Add Provider' : `Edit Provider: ${editingProvider}`}
                size="lg"
                footer={
                    <div className="flex w-full justify-between items-center">
                        <div className="text-xs text-muted-foreground">
                            Modular providers are automatically suffixed for their capability (e.g., <code>openai_stt</code>, <code>openai_llm</code>, <code>openai_tts</code>).
                        </div>
                        <div className="flex items-center gap-2">
                            <button
                                onClick={() => handleTestConnection(providerForm.name || 'new_provider', providerForm)}
                                disabled={form.saving || testingProviders.has(providerForm.name) || !providerForm.name}
                                className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-4 py-2"
                            >
                                {testingProviders.has(providerForm.name || 'new_provider') ? (
                                    <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                                ) : (
                                    <Server className="w-4 h-4 mr-2" />
                                )}
                                Test Connection
                            </button>

                        </div>
                        <div className="flex gap-2">
                            <button
                                onClick={()=>void closeEditor()}
                                className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-4 py-2"
                            >
                                Cancel
                            </button>
                        </div>
                    </div>
                }
            >
                <ProviderSettingsSections settingsTab={routeProviderKey?settingsTab:'all'}><fieldset disabled={form.saving} className="space-y-4">
                    {getTestResult(providerForm.name || 'new_provider', providerForm) && (
                        <div role="status" aria-label="Connection test result" className={`rounded-lg border p-3 text-sm break-words ${getTestResult(providerForm.name || 'new_provider', providerForm)?.success ? 'border-green-500/30 bg-green-500/10 text-green-700 dark:text-green-400' : 'border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-400'}`}>
                            {getTestResult(providerForm.name || 'new_provider', providerForm)?.message}
                        </div>
                    )}
<ProviderFormSection tab="connection">                    <div className="rounded-lg border border-border bg-card/40 p-4 space-y-3">
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <div className="space-y-2">
                                <div className="flex items-center gap-1.5">
                                    <Field className="text-sm font-medium" label={<>Provider Key</>} help={
                                            <>
                                                <strong>Provider Key</strong> — the unique YAML identifier for this provider instance.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Lowercase, digits, <code>_</code>, <code>-</code>, <code>.</code> only — no spaces</li>
                                                    <li>Used in the dialplan to route calls: <code>Set(AI_PROVIDER=&lt;key&gt;)</code></li>
                                                    <li><strong>Immutable</strong> after creation — clone to rename</li>
                                                    <li>For multi-tenant, prefix with the tenant: <code>acme_grok</code>, <code>globex_grok</code></li>
                                                </ul>
                                            </>
                                        }><span/></Field>

                                </div>
                                <TextInput
                                    className="w-full p-2 rounded border border-input bg-background"
                                    value={providerForm.name || ''}
                                    disabled={!isNewProvider}
                                    onChange={(e) => setProviderForm({ ...providerForm, name: e.target.value.toLowerCase().replace(/[^a-z0-9_.-]/g, '') })}
                                    placeholder="acme_google_live"
                                    autoComplete="off"
                                    spellCheck={false}
                                />
                            </div>
                            {isFullAgentProvider(providerForm) && (
                                <div className="space-y-2">
                                    <div className="flex items-center gap-1.5">
                                        <Field className="text-sm font-medium" label={<>Provider Type</>} help={
                                                <>
                                                    <strong>Provider Type</strong> — which engine adapter handles calls for this instance.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Determines which form fields appear below (different providers expose different settings)</li>
                                                        <li><strong>Immutable</strong> after creation</li>
                                                        <li>Each type's defaults populate from the Templates modal</li>
                                                        <li><code>local</code> = full-agent mode for the on-premises Local AI Server</li>
                                                    </ul>
                                                </>
                                            }><span/></Field>

                                    </div>
                                    <Select
                                        className="w-full p-2 rounded border border-input bg-background"
                                        // Show the resolved concrete kind so a canonical legacy
                                        // entry (e.g. google_live: { type: full }) displays correctly
                                        // instead of falling back to the first option. #436
                                        value={getEffectiveFullAgentKind(providerForm, editingProvider || undefined) || providerForm.type || 'openai_realtime'}
                                        disabled={!isNewProvider}
                                        onChange={(e) => setProviderForm({ ...providerForm, type: e.target.value, capabilities: ['stt', 'llm', 'tts'] })}
                                    >
                                        <option value="openai_realtime">OpenAI Realtime</option>
                                        <option value="deepgram">Deepgram Voice Agent</option>
                                        <option value="google_live">Google Live</option>
                                        <option value="elevenlabs_agent">ElevenLabs Agent</option>
                                        <option value="grok">xAI Grok Voice Agent</option>
                                        <option value="local">Local</option>
                                    </Select>
                                </div>
                            )}
                            <div className="space-y-2">
                                <div className="flex items-center gap-1.5">
                                    <Field className="text-sm font-medium" label={<>Display Name</>} help={
                                            <>
                                                <strong>Display Name</strong> — friendly label shown in the dashboard topology and Providers list.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Falls back to the YAML key when blank</li>
                                                    <li>Use the customer / tenant name for clarity in multi-instance setups (e.g. "Acme Google Live")</li>
                                                    <li>Doesn't affect routing — pure cosmetic</li>
                                                </ul>
                                            </>
                                        }><span/></Field>

                                </div>
                                <TextInput
                                    className="w-full p-2 rounded border border-input bg-background"
                                    value={providerForm.display_name || ''}
                                    onChange={(e) => setProviderForm({ ...providerForm, display_name: e.target.value })}
                                    // Placeholder mirrors the selected provider type so it reads
                                    // sensibly while the user is editing (was hard-coded to
                                    // "Acme Google Live" regardless of provider type).
                                    placeholder={(() => {
                                        const t = (providerForm.type || '').toLowerCase();
                                        const kindLabel =
                                            t === 'openai_realtime' ? 'OpenAI Realtime' :
                                            t === 'google_live' ? 'Google Live' :
                                            t === 'deepgram' ? 'Deepgram' :
                                            t === 'elevenlabs_agent' || t === 'elevenlabs' ? 'ElevenLabs' :
                                            t === 'grok' ? 'Grok' :
                                            t === 'local' ? 'Local' :
                                            t ? t.charAt(0).toUpperCase() + t.slice(1) :
                                            'Provider';
                                        return `Acme ${kindLabel}`;
                                    })()}
                                    autoComplete="off"
                                    spellCheck={false}
                                />
                            </div>
                            <div className="space-y-2">
                                <div className="flex items-center gap-1.5">
                                    <Field className="text-sm font-medium" label={<>Customer</>} help={
                                            <>
                                                <strong>Customer</strong> — optional tenant identifier for multi-instance deployments.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Shown in the dashboard sub-row to distinguish instances of the same provider kind</li>
                                                    <li>Helps you tell apart e.g. <code>acme_grok</code> from <code>globex_grok</code> at a glance</li>
                                                    <li>Doesn't affect routing or billing — purely a label</li>
                                                </ul>
                                            </>
                                        }><span/></Field>

                                </div>
                                <TextInput
                                    className="w-full p-2 rounded border border-input bg-background"
                                    value={providerForm.customer || ''}
                                    onChange={(e) => setProviderForm({ ...providerForm, customer: e.target.value })}
                                    placeholder="Acme"
                                    autoComplete="off"
                                    spellCheck={false}
                                />
                            </div>
                        </div>
                    </div>

                    {!isFullAgentProvider(providerForm) && (
                        <div className="rounded-lg border border-border bg-card/40 p-4 space-y-3">
                            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                <div className="space-y-2">
                                    <div className="flex items-center gap-1.5">
                                        <Field className="text-sm font-medium" label={<>Capability (required)</>} help={
                                                <>
                                                    <strong>Capability</strong> — which pipeline slot this modular provider fills.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li><code>STT</code> — Speech-to-Text (transcription)</li>
                                                        <li><code>LLM</code> — Large Language Model (reasoning)</li>
                                                        <li><code>TTS</code> — Text-to-Speech (synthesis)</li>
                                                        <li>Pipelines reference providers by capability — only one per provider</li>
                                                        <li>The YAML key gets auto-suffixed (e.g. <code>_stt</code>) for clarity</li>
                                                        <li><strong>Immutable</strong> after first save</li>
                                                    </ul>
                                                </>
                                            }><span/></Field>

                                    </div>
                                    <Select
                                        className="w-full p-2 rounded border border-input bg-background"
                                        value={Array.isArray(providerForm.capabilities) && providerForm.capabilities.length === 1 ? providerForm.capabilities[0] : ''}
                                        disabled={!isNewProvider && Array.isArray(providerForm.capabilities) && providerForm.capabilities.length === 1}
                                        onChange={(e) => handleSetModularCapability(e.target.value as Capability)}
                                    >
                                        <option value="">Select capability...</option>
                                        <option value="stt">Speech-to-Text (STT)</option>
                                        <option value="llm">Large Language Model (LLM)</option>
                                        <option value="tts">Text-to-Speech (TTS)</option>
                                    </Select>
                                    <p className="text-xs text-muted-foreground">
                                        Determines which pipeline slot this provider appears in. Saved providers will persist this in YAML.
                                    </p>
                                </div>
                            </div>

                            {(() => {
                                const declared = Array.isArray(providerForm.capabilities) && providerForm.capabilities.length === 1
                                    ? (providerForm.capabilities[0] as Capability)
                                    : null;
                                const suffix = capabilityFromKey(providerForm.name || '');
                                if (!declared || !suffix || declared === suffix) return null;
                                const suggested = ensureModularKey(stripModularSuffix((providerForm.name || '').toLowerCase()), declared);
                                return (
                                    <div className="bg-amber-500/10 border border-amber-500/30 text-amber-700 dark:text-amber-400 p-3 rounded-md text-sm">
                                        <div className="font-semibold mb-1">Capability/name mismatch</div>
                                        <div>
                                            This provider name ends with <code className="px-1 rounded bg-muted">_{suffix}</code> but capabilities says{' '}
                                            <code className="px-1 rounded bg-muted">{declared}</code>. Pipelines will trust capabilities.
                                        </div>
                                        <div className="mt-2">
                                            Suggested fix: rename to <code className="px-1 rounded bg-muted">{suggested}</code>.
                                        </div>
                                    </div>
                                );
                            })()}
                        </div>
                    )}

</ProviderFormSection>
<ProviderFormSection tab="audio">                    {!isNewProvider && editingProvider && (
                        <div className="flex flex-col gap-3 rounded-lg border border-border bg-muted/20 p-4 sm:flex-row sm:items-center sm:justify-between">
                            <div>
                                <div className="text-sm font-semibold">Audio recovery</div>
                                <p className="mt-1 text-xs text-muted-foreground">
                                    Restore the shipped audio contract for this provider without changing credentials, models, voices, prompts, or provider identity.
                                </p>
                            </div>
                            <AudioResetButton
                                scope="provider"
                                target={editingProvider}
                                onResetComplete={() => handleProviderAudioResetComplete(editingProvider,editorGeneration)}
                            />
                        </div>
                    )}

</ProviderFormSection>
                    <SetPerAgentNotice prefix={'providers.'+editingProvider} existing={!isNewProvider} report={report} providerDisabled={providerForm.enabled===false}>
                        {renderProviderForm()}
                    </SetPerAgentNotice>
                </fieldset></ProviderSettingsSections>
            </ProviderEditor>

            {/* Add Provider Templates Modal */}
            <Modal
                isOpen={showAddProvidersModal}
                onClose={() => setShowAddProvidersModal(false)}
                title="Add Provider Templates"
                size="md"
                footer={
                    <div className="flex justify-end gap-2">
                        <button
                            onClick={() => setShowAddProvidersModal(false)}
                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-4 py-2"
                        >
                            Cancel
                        </button>
                        <button
                            onClick={handleAddSelectedProviders}
                            disabled={selectedTemplates.length === 0}
                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
                        >
                            Add Selected
                        </button>
                    </div>
                }
            >
                <div className="space-y-4">
                    <p className="text-sm text-muted-foreground">
                        Select provider templates to add. Templates are added <strong>disabled</strong> by default.
                        Configure API keys in the Environment page, then enable the provider.
                    </p>
                    <div className="space-y-2">
                        <h4 className="text-sm font-medium">Full Agents (Cloud)</h4>
                        {[
                            {
                                id: 'openai_realtime',
                                name: 'OpenAI Realtime',
                                desc: 'GPT-4o real-time voice agent',
                                doc: 'https://platform.openai.com/docs/guides/realtime',
                                tooltip: (
                                    <>
                                        <strong>OpenAI Realtime</strong> — native speech-to-speech with the <code>gpt-realtime</code> model family (current default: gpt-realtime-2.1).
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Usage-based pricing varies by model and audio/text token mix.</li>
                                            <li>10 voices (alloy, echo, ash, ballad, cedar, coral, marin, sage, shimmer, verse)</li>
                                            <li>Server-side VAD, native barge-in</li>
                                            <li>Most natural conversational quality</li>
                                            <li>Requires <code>OPENAI_API_KEY</code> with Realtime API access</li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'deepgram',
                                name: 'Deepgram',
                                desc: 'Nova/Flux STT and Aura/Flux TTS voice agent',
                                doc: 'https://developers.deepgram.com/docs/voice-agent',
                                tooltip: (
                                    <>
                                        <strong>Deepgram Voice Agent</strong> — Nova/Flux STT and Aura/Flux TTS, with a managed reasoning model.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>~8¢/min</li>
                                            <li>Lowest STT latency (Nova-3)</li>
                                            <li>Flux variant available for sub-200ms turn-taking</li>
                                            <li>Best for enterprise telephony workloads</li>
                                            <li>Requires <code>DEEPGRAM_API_KEY</code></li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'google_live',
                                name: 'Google Live',
                                desc: 'Gemini 2.5 Native Audio real-time agent',
                                doc: 'https://ai.google.dev/gemini-api/docs/live',
                                tooltip: (
                                    <>
                                        <strong>Google Gemini Live</strong> — fastest response time + best multilingual support.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>~1.5¢/min (cheapest cloud option)</li>
                                            <li>&lt;1s response latency</li>
                                            <li>24+ languages out of the box</li>
                                            <li>Two auth modes: Developer API or Vertex AI</li>
                                            <li>Requires <code>GOOGLE_API_KEY</code> or service-account JSON</li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'elevenlabs_agent',
                                name: 'ElevenLabs Agent',
                                desc: 'ElevenLabs conversational AI',
                                doc: 'https://elevenlabs.io/docs/conversational-ai/overview',
                                tooltip: (
                                    <>
                                        <strong>ElevenLabs Conversational AI</strong> — premium voice quality, hosted agent platform.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>~8–10¢/min</li>
                                            <li>Highest TTS voice quality (eleven_flash_v2_5)</li>
                                            <li>Voice cloning supported in ElevenLabs dashboard</li>
                                            <li>Best for English-first deployments</li>
                                            <li>Requires <code>ELEVENLABS_API_KEY</code> + <code>ELEVENLABS_AGENT_ID</code></li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'grok',
                                name: 'xAI Grok Voice Agent',
                                desc: 'Grok Voice (μ-law direct, built-in and cloned voices)',
                                doc: 'https://docs.x.ai/developers/models/speech-to-speech',
                                tooltip: (
                                    <>
                                        <strong>xAI Grok Voice Agent</strong>
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Built-in xAI voices and custom cloned IDs</li>
                                            <li>μ-law direct @ 8 kHz — no resampling for telephony</li>
                                            <li>Configurable speech speed, transcription hints and pronunciations</li>
                                            <li>Multi-instance ready (per-tenant keys via secret files)</li>
                                            <li>Requires <code>XAI_API_KEY</code></li>
                                        </ul>
                                    </>
                                ),
                            },
                        ].map(template => (
                            <label key={template.id} className="flex items-start gap-3 p-3 border rounded-lg hover:bg-accent/50 cursor-pointer">
                                <TextInput
                                    type="checkbox"
                                    checked={selectedTemplates.includes(template.id)}
                                    onChange={(e) => {
                                        if (e.target.checked) {
                                            setSelectedTemplates([...selectedTemplates, template.id]);
                                        } else {
                                            setSelectedTemplates(selectedTemplates.filter(t => t !== template.id));
                                        }
                                    }}
                                    disabled={!!config.providers?.[template.id]}
                                    className="mt-1"
                                />
                                <div className="flex-1">
                                    <div className="flex items-center gap-2">
                                        <span className="font-medium">{template.name}</span>
                                        {/* Hover for pricing, voice options, env var requirements, doc link. */}
                                        <span
                                            // Tooltip is a button — keep clicks from toggling the parent
                                            // <label>'s checkbox when the user clicks the help icon.
                                            onClick={(e) => e.preventDefault()}
                                        >
                                            <HelpTooltip
                                                content={template.tooltip}
                                                link={template.doc}
                                                linkText="Setup docs"
                                            />
                                        </span>
                                        {config.providers?.[template.id] && (
                                            <span className="text-xs bg-muted text-muted-foreground px-2 py-0.5 rounded">Already exists</span>
                                        )}
                                    </div>
                                    <p className="text-xs text-muted-foreground">{template.desc}</p>
                                </div>
                            </label>
                        ))}
                    </div>
                    <div className="space-y-2">
                        <h4 className="text-sm font-medium">Modular Providers (Local)</h4>
                        <label className="flex items-start gap-3 p-3 border rounded-lg hover:bg-accent/50 cursor-pointer">
                            <TextInput
                                type="checkbox"
                                checked={selectedTemplates.includes('local_modular')}
                                onChange={(e) => {
                                    if (e.target.checked) {
                                        setSelectedTemplates([...selectedTemplates, 'local_modular']);
                                    } else {
                                        setSelectedTemplates(selectedTemplates.filter(t => t !== 'local_modular'));
                                    }
                                }}
                                disabled={!!(config.providers?.local_stt && config.providers?.local_llm && config.providers?.local_tts)}
                                className="mt-1"
                            />
                            <div className="flex-1">
                                <div className="flex items-center gap-2">
                                    <span className="font-medium">Local Modular (STT + LLM + TTS)</span>
                                    <span onClick={(e) => e.preventDefault()}>
                                        <HelpTooltip
                                            content={
                                                <>
                                                    <strong>Local Modular Stack</strong> — three role-split providers backed by the on-premises Local AI Server.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>~0.2¢/min (Kroko ASR + Kokoro/Piper TTS)</li>
                                                        <li>100% on-premises — no API egress for audio</li>
                                                        <li>Requires 4+ CPU cores; GPU optional for faster inference</li>
                                                        <li>Use these slots inside a Pipeline (mix &amp; match with cloud roles)</li>
                                                        <li>No API key needed</li>
                                                    </ul>
                                                </>
                                            }
                                            link="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk#local-hybrid"
                                            linkText="Setup docs"
                                        />
                                    </span>
                                    {config.providers?.local_stt && config.providers?.local_llm && config.providers?.local_tts && (
                                        <span className="text-xs bg-muted text-muted-foreground px-2 py-0.5 rounded">Already exists</span>
                                    )}
                                </div>
                                <p className="text-xs text-muted-foreground">Adds local_stt, local_llm, local_tts for pipeline use</p>
                            </div>
                        </label>
                    </div>
                    <div className="space-y-2">
                        <h4 className="text-sm font-medium">Modular Providers (Cloud)</h4>
                        {[
                            {
                                id: 'google_llm',
                                name: 'Google Gemini LLM',
                                desc: 'Gemini models through the native Google Generative Language API',
                                doc: 'https://ai.google.dev/gemini-api/docs',
                                tooltip: (
                                    <>
                                        <strong>Google Gemini LLM</strong> — modular LLM slot for post-call summaries and pipelines.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Native Google <code>generateContent</code> API</li>
                                            <li>Default model: <code>gemini-3.8-flash</code></li>
                                            <li>Free-tier availability depends on Google account, region, and quota</li>
                                            <li>Requires <code>GOOGLE_API_KEY</code></li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'telnyx_llm',
                                name: 'Telnyx LLM',
                                desc: 'Telnyx AI Inference (OpenAI-compatible /chat/completions)',
                                doc: 'https://developers.telnyx.com/docs/inference/getting-started/index',
                                tooltip: (
                                    <>
                                        <strong>Telnyx LLM</strong> — modular LLM slot. Use inside a Pipeline alongside any STT/TTS.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>OpenAI-compatible <code>/chat/completions</code> endpoint</li>
                                            <li>Default model: <code>{providerDefault('telnyx', 'chat_model')}</code></li>
                                            <li>Pay per token (~$0.40 / 1M input)</li>
                                            <li>Requires <code>TELNYX_API_KEY</code></li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'deepseek_llm',
                                name: 'DeepSeek LLM',
                                desc: 'DeepSeek V4 via the official OpenAI-compatible API',
                                doc: 'https://api-docs.deepseek.com/quick_start/pricing/',
                                tooltip: (
                                    <>
                                        <strong>DeepSeek LLM</strong> — modular LLM slot for post-call summaries and pipelines.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Official OpenAI-compatible <code>/chat/completions</code> endpoint</li>
                                            <li>Default model: <code>{providerDefault('deepseek', 'chat_model')}</code></li>
                                            <li>Also supports <code>deepseek-v4-pro</code></li>
                                            <li>Requires <code>DEEPSEEK_API_KEY</code></li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'azure_stt',
                                name: 'Azure STT',
                                desc: 'Microsoft Azure Speech-to-Text (realtime or fast transcription)',
                                doc: 'https://learn.microsoft.com/en-us/azure/ai-services/speech-service/',
                                tooltip: (
                                    <>
                                        <strong>Azure STT</strong> — modular STT slot.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Two variants: realtime streaming OR fast transcription</li>
                                            <li>100+ languages with auto-detection</li>
                                            <li>~$1/hour realtime; pay-per-second fast transcription</li>
                                            <li>Requires <code>AZURE_SPEECH_KEY</code> + region (e.g. eastus)</li>
                                        </ul>
                                    </>
                                ),
                            },
                            {
                                id: 'azure_tts',
                                name: 'Azure TTS',
                                desc: 'Microsoft Azure Text-to-Speech (neural voices, SSML)',
                                doc: 'https://learn.microsoft.com/en-us/azure/ai-services/speech-service/text-to-speech',
                                tooltip: (
                                    <>
                                        <strong>Azure TTS</strong> — modular TTS slot.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>400+ neural voices across 140 languages</li>
                                            <li>Full SSML support (pitch, rate, emphasis)</li>
                                            <li>~$16 / 1M characters (Neural)</li>
                                            <li>Output formats include μ-law @ 8 kHz for telephony</li>
                                            <li>Requires <code>AZURE_SPEECH_KEY</code> + region</li>
                                        </ul>
                                    </>
                                ),
                            },
                        ].map(template => (
                            <label key={template.id} className="flex items-start gap-3 p-3 border rounded-lg hover:bg-accent/50 cursor-pointer">
                                <TextInput
                                    type="checkbox"
                                    checked={selectedTemplates.includes(template.id)}
                                    onChange={(e) => {
                                        if (e.target.checked) {
                                            setSelectedTemplates([...selectedTemplates, template.id]);
                                        } else {
                                            setSelectedTemplates(selectedTemplates.filter(t => t !== template.id));
                                        }
                                    }}
                                    disabled={!!config.providers?.[template.id]}
                                    className="mt-1"
                                />
                                <div className="flex-1">
                                    <div className="flex items-center gap-2">
                                        <span className="font-medium">{template.name}</span>
                                        <span onClick={(e) => e.preventDefault()}>
                                            <HelpTooltip
                                                content={template.tooltip}
                                                link={template.doc}
                                                linkText="Setup docs"
                                            />
                                        </span>
                                        {config.providers?.[template.id] && (
                                            <span className="text-xs bg-muted text-muted-foreground px-2 py-0.5 rounded">Already exists</span>
                                        )}
                                    </div>
                                    <p className="text-xs text-muted-foreground">{template.desc}</p>
                                </div>
                            </label>
                        ))}
                    </div>
                </div>
            </Modal>
        </fieldset>
    );
};

export default ProvidersPage;
