import { showServiceRecovery, serviceRecoveryMessage } from '../../utils/serviceRecovery';
import { Field, Select, TextInput, Toggle } from '@/components/ui';
import { envStrings, isSecretMarker } from '../../utils/envValue';
import { useState, useEffect, useCallback, useLayoutEffect, useRef } from 'react';
import { useAsyncScope } from '../../hooks/useAsyncScope';
import { RefreshCw, CheckCircle2, AlertTriangle, Play } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { PageHeader } from '../../components/ui/PageHeader';
import { StatusBadge, type BadgeTone } from '../../components/ui/StatusBadge';
import { Figure, SummaryCard } from '../../components/ui/SummaryCard';
import { TabStrip } from '../../components/shell/TabStrip';
import { ModelLibrary, libraryType, type CatalogFit, type DownloadState, type InstalledModel, type ModelInfo, type ModelType } from '../../components/models/ModelLibrary';
import LLMPage from '../Advanced/LLMPage';
import { formatBytes, relativeTime } from './systemFormat';
import HelpTooltip from '../../components/ui/HelpTooltip';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { useLiveStatus, type LiveStatusComponent } from '../../hooks/useLiveStatus';
import { compareLiveObservations, type LiveObservation, agePipelineUsage, savedPipelineLLM, pipelineLLMLimits, useExpiringPipelineLLM, type PipelineLLM } from '../../utils/liveStatus';
import { RebuildBackendDialog } from '../../components/models/RebuildBackendDialog';
import { CustomModelsPanel } from '../../components/models/CustomModelsPanel';
import axios from 'axios';
import { notify } from '../../components/ui/notify';

interface DownloadProgress {
    bytes_downloaded: number;
    total_bytes: number;
    percent: number;
    speed_bps: number;
    eta_seconds: number | null;
    current_file: string;
}

interface ActiveModels {
    stt: { backend: string; path: string; loaded: boolean; display?: string; language?: string | null; device?: string | null; compute_type?: string | null; sherpa_model_type?: string | null; sherpa_model_family?: string | null; sherpa_sense_voice_language?: string | null; sherpa_sense_voice_use_itn?: boolean | null; tone_decoder_type?: string | null };
    tts: { backend: string; path: string; loaded: boolean; display?: string };
    llm: {
        path: string;
        loaded: boolean;
        display?: string;
        config?: {
            context?: number;
            batch?: number;
            threads?: number;
            max_tokens?: number;
            gpu_layers?: number | null;
        };
        prompt_fit?: {
            system_prompt_chars?: number;
            system_prompt_tokens?: number | null;
            safe_max_tokens?: number | null;
        };
        auto_context?: {
            enabled?: boolean;
            source?: string;
            selected_context?: number;
            candidates?: number[];
        };
        tool_capability?: {
            level?: string;
            source?: string;
            model?: string;
            notes?: string;
        };
    };
}

// SenseVoice model directories are auto-detected by local-ai-server; the name is a UI hint only.
const isSenseVoicePath = (value?: string | null) => /sense[-_]?voice/i.test(value || '');

interface AvailableModels {
    stt: Record<string, { name: string; path: string }[]>;
    tts: Record<string, { name: string; path: string }[]>;
    llm: { name: string; path: string }[];
}

interface BackendCapabilities {
    stt?: {
        tone?: { available: boolean; reason?: string };
        faster_whisper?: { available: boolean; reason?: string };
        kroko_embedded?: { available: boolean; reason?: string };
        whisper_cpp?: { available: boolean; reason?: string };
    };
    tts?: {
        silero?: { available: boolean; reason?: string };
        melotts?: { available: boolean; reason?: string };
    };
}

interface CompatibilityIssue {
    key: string;
    message: string;
    requiresRebuild: boolean;
}

interface RuntimeGpuStatus {
    host_preflight_detected?: boolean | null;
    host_preflight_raw?: string | null;
    runtime_detected?: boolean;
    runtime_usable?: boolean;
    source?: string;
    name?: string | null;
    memory_gb?: number | null;
    error?: string | null;
    checked_at_epoch_ms?: number | null;
}

interface ApplyProgressState {
    phase: 'preparing' | 'rebuilding' | 'switching' | 'restarting' | 'verifying' | 'done' | 'error';
    percent: number;
    message: string;
    startedAt: number;
    elapsedSeconds: number;
    details: string[];
}

type ServerStatus = 'connected' | 'degraded' | 'error' | 'loading';

type LoadEngine = 'stt' | 'llm' | 'tts';
interface LoadContext {
    serverStatus: ServerStatus;
    runtimeMode: string | null;
    models: Partial<Record<LoadEngine, { path: string; loaded: boolean }>> | null;
    /** Minimal mode with a pipeline that uses its own LLM: the built-in LLM is unloaded on purpose. */
    llmNotUsed?: boolean;
}

/** Three-tier load status (green loaded · amber expected gap · red blocker · grey while checking). */
// eslint-disable-next-line react-refresh/only-export-components
export function loadState(engine: LoadEngine, { serverStatus, runtimeMode, models, llmNotUsed }: LoadContext): { tone: BadgeTone; label: string } {
    if (serverStatus === 'loading') return { tone: 'neutral', label: 'Checking…' };
    if (serverStatus === 'error') return { tone: 'failed', label: 'Unreachable' };
    if (engine === 'llm' && llmNotUsed) return { tone: 'neutral', label: 'Not used' };
    const model = models?.[engine];
    if (model?.loaded) return { tone: 'completed', label: 'Loaded' };
    const expected = serverStatus === 'degraded' || (engine === 'llm' && runtimeMode === 'minimal') || !model?.path;
    return { tone: expected ? 'abandoned' : 'failed', label: 'Not loaded' };
}

const MODEL_TABS = [
    { id: 'runtime', label: 'Runtime' },
    { id: 'library', label: 'Model library' },
    { id: 'community', label: 'Community models' },
] as const;

const headerButton = 'inline-flex items-center rounded-lg border border-border bg-surface-1 px-2 py-1 text-xs font-medium hover:bg-surface-2 disabled:opacity-50';

const ModelsPage = () => {
    const { confirm } = useConfirmDialog();
    const liveStatus = useLiveStatus();
    const { isMounted, beginRead, cancelRead, later, clearLater, every, clearEvery } = useAsyncScope();
    const latestLive = useRef({ snapshot: liveStatus.snapshot, usable: !liveStatus.loading && !liveStatus.error });
    useLayoutEffect(() => {
        latestLive.current = { snapshot: liveStatus.snapshot, usable: !liveStatus.loading && !liveStatus.error };
    }, [liveStatus.snapshot, liveStatus.loading, liveStatus.error]);
    const acceptedObservation = useRef<LiveObservation | null>(null);
    const downloadOwner = useRef<object | null>(null);
    const downloadTimer = useRef<number | undefined>(undefined);

    const [catalog, setCatalog] = useState<{ stt: ModelInfo[]; tts: ModelInfo[]; llm: ModelInfo[] }>({ stt: [], tts: [], llm: [] });
    const [installedModels, setInstalledModels] = useState<InstalledModel[]>([]);
    const [languageNames, setLanguageNames] = useState<Record<string, string>>({});
    const [regionNames, setRegionNames] = useState<Record<string, string>>({});
    const [loading, setLoading] = useState(true);
    const [downloadingModel, setDownloadingModel] = useState<string | null>(null);
    const [downloadProgress, setDownloadProgress] = useState<DownloadProgress | null>(null);
    const [deletingModel, setDeletingModel] = useState<string | null>(null);

    // Active models state (from Local AI Server)
    const [activeModels, setActiveModels] = useState<ActiveModels | null>(null);
    const [availableModels, setAvailableModels] = useState<AvailableModels | null>(null);
    const [serverStatus, setServerStatus] = useState<ServerStatus>('loading');
    const [restarting, setRestarting] = useState(false);
    const [pendingChanges, setPendingChanges] = useState<{ stt?: string; tts?: string; llm?: string }>({});
    const [pendingSttExtra, setPendingSttExtra] = useState<{ language?: string; device?: string; compute_type?: string; sherpa_model_type?: string; sherpa_vad_model_path?: string; sherpa_sense_voice_language?: string; sherpa_sense_voice_use_itn?: boolean; tone_decoder_type?: string; tone_kenlm_path?: string }>({});
    const [pendingLlmConfig, setPendingLlmConfig] = useState<{ context?: number; max_tokens?: number }>({});
    const [pendingRuntimeConfig, setPendingRuntimeConfig] = useState<{ enable_filler_audio?: boolean; llm_streaming_tts_overlap?: boolean }>({});
    const [startingServer, setStartingServer] = useState(false);
    const [capabilities, setCapabilities] = useState<BackendCapabilities | null>(null);
    const [envConfig, setEnvConfig] = useState<Record<string, string>>({});
    const [forceIncompatibleApply, setForceIncompatibleApply] = useState(false);
    const [runtimeGpu, setRuntimeGpu] = useState<RuntimeGpuStatus | null>(null);
    const [runtimeMode, setRuntimeMode] = useState<string | null>(null);
    const [pipelineLLMObservation, setPipelineLLM] = useState<PipelineLLM | null>(null);
    const pipelineLLM = useExpiringPipelineLLM(pipelineLLMObservation);
    const [applyProgress, setApplyProgress] = useState<ApplyProgressState | null>(null);
    const [checkedAt, setCheckedAt] = useState<number | null>(null);
    const [catalogFit, setCatalogFit] = useState<CatalogFit | null>(null);
    const [modelDownloads, setModelDownloads] = useState<DownloadState[]>([]);
    const [serverStats, setServerStats] = useState<{ cpu: number | null; memory: number | null; cores: number | null; calls: number | null } | null>(null);
    const [searchParams] = useSearchParams();
    const pageTab = MODEL_TABS.find(tab => tab.id === searchParams.get('tab'))?.id ?? 'runtime';
    const fitType = libraryType(searchParams.get('type'));

    // Rebuild dialog state
    const [rebuildDialog, setRebuildDialog] = useState<{
        isOpen: boolean;
        backend: string;
        backendDisplayName: string;
        estimatedSeconds: number;
    }>({ isOpen: false, backend: '', backendDisplayName: '', estimatedSeconds: 180 });

    const openRebuildDialog = (backend: string, displayName: string, estimatedSeconds: number = 180) => {
        setRebuildDialog({
            isOpen: true,
            backend,
            backendDisplayName: displayName,
            estimatedSeconds,
        });
    };

    const closeRebuildDialog = () => {
        setRebuildDialog(prev => ({ ...prev, isOpen: false }));
    };

    const handleRebuildComplete = (success: boolean) => {
        if (success) {
            showToast('Backend enabled successfully! Refresh models to see changes.', 'success');
            fetchModels();
            fetchActiveModels();
        }
    };

    const hydrateLocalAIStatus = useCallback((details: any, status: ServerStatus) => {
        setServerStatus(status);
        setCheckedAt(Date.now());
        setRuntimeGpu((details?.gpu || null) as RuntimeGpuStatus | null);
        setRuntimeMode((details?.config?.runtime_mode || details?.runtime_mode || null) as string | null);
        setPipelineLLM(savedPipelineLLM(details));
        setActiveModels({
            stt: {
                backend: details?.models?.stt?.backend || 'unknown',
                path: details?.models?.stt?.path || '',
                loaded: details?.models?.stt?.loaded || false,
                display: details?.models?.stt?.display || '',
                language: details?.models?.stt?.language || null,
                device: details?.models?.stt?.device || null,
                compute_type: details?.models?.stt?.compute_type || null,
                sherpa_model_type: details?.models?.stt?.sherpa_model_type || null,
                sherpa_model_family: details?.models?.stt?.sherpa_model_family || null,
                sherpa_sense_voice_language: details?.models?.stt?.sherpa_sense_voice_language || null,
                sherpa_sense_voice_use_itn: details?.models?.stt?.sherpa_sense_voice_use_itn ?? null,
                tone_decoder_type: details?.models?.stt?.tone_decoder_type || null,
            },
            tts: {
                backend: details?.models?.tts?.backend || 'unknown',
                path: details?.models?.tts?.path || '',
                loaded: details?.models?.tts?.loaded || false,
                display: details?.models?.tts?.display || ''
            },
            llm: {
                path: details?.models?.llm?.path || '',
                loaded: details?.models?.llm?.loaded || false,
                display: details?.models?.llm?.display || '',
                config: details?.models?.llm?.config || {},
                prompt_fit: details?.models?.llm?.prompt_fit || {},
                auto_context: details?.models?.llm?.auto_context || {},
                tool_capability: details?.models?.llm?.tool_capability || {}
            }
        });
    }, []);

    const applyLocalAILiveStatus = useCallback((component?: LiveStatusComponent | null): boolean => {
        if (!component) return false;
        // Cached observations must not override a current direct health check.
        // This applies to both the HTTP snapshot and subsequent stream events.
        if (component.freshness !== 'fresh') return false;
        if (component.state === 'ready' || component.state === 'degraded') {
            hydrateLocalAIStatus(component.details || {}, component.state === 'ready' ? 'connected' : 'degraded');
            return true;
        }
        if (component.state !== 'error' && component.state !== 'unreachable') {
            return false;
        }
        setServerStatus('error');
        setRuntimeGpu(null);
        setRuntimeMode(null);
        setPipelineLLM(null);
        return true;
    }, [hydrateLocalAIStatus]);

    // Shared toast and bell: errors and long-running results (downloads, rebuilds, model switches) are recorded.
    const showToast = useCallback((message: string, type: 'success' | 'error' | 'warning', record = type === 'error') => {
        if (!isMounted()) return;
        notify(type === 'warning' ? 'info' : type, message, { record });
    }, [isMounted]);

    const fetchModels = useCallback(async () => {
        const request = beginRead('catalog');
        if (!request) return;
        setLoading(true);
        try {
            // Fetch catalog
            const catalogRes = await axios.get('/api/wizard/local/available-models', { signal: request.signal, timeout: 15000 });
            if (!request.isCurrent()) return;
            if (catalogRes.data) {
                setCatalog(catalogRes.data.catalog);
                setLanguageNames(catalogRes.data.language_names || {});
                setRegionNames(catalogRes.data.region_names || {});
            }

            // Fetch installed models from local-ai-server
            const installedRes = await axios.get('/api/local-ai/models', { signal: request.signal, timeout: 15000 });
            if (!request.isCurrent()) return;
            if (installedRes.data) {
                // Flatten the nested response into a single array
                const models: InstalledModel[] = [];

                // Process STT models (grouped by backend)
                if (installedRes.data.stt) {
                    Object.entries(installedRes.data.stt).forEach(([_, backendModels]: [string, any]) => {
                        if (Array.isArray(backendModels)) {
                            backendModels.forEach((m: any) => {
                                models.push({
                                    name: m.name,
                                    path: m.path,
                                    size_mb: m.size_mb || 0,
                                    type: 'stt'
                                });
                            });
                        }
                    });
                }

                // Process TTS models (grouped by backend)
                if (installedRes.data.tts) {
                    Object.entries(installedRes.data.tts).forEach(([_, backendModels]: [string, any]) => {
                        if (Array.isArray(backendModels)) {
                            backendModels.forEach((m: any) => {
                                models.push({
                                    name: m.name,
                                    path: m.path,
                                    size_mb: m.size_mb || 0,
                                    type: 'tts'
                                });
                            });
                        }
                    });
                }

                // Process LLM models (flat array)
                if (Array.isArray(installedRes.data.llm)) {
                    installedRes.data.llm.forEach((m: any) => {
                        models.push({
                            name: m.name,
                            path: m.path,
                            size_mb: m.size_mb || 0,
                            type: 'llm'
                        });
                    });
                }

                setInstalledModels(models);
            }
        } catch (err) {
            if (request.isCurrent()) console.error('Failed to fetch models', err);
        } finally {
            if (request.isCurrent()) setLoading(false);
            request.finish();
        }
    }, [beginRead]);

    // Fetch active models from Local AI Server health
    const fetchActiveModels = useCallback(async (skipIfPending = false) => {
        const request = beginRead('active-models', skipIfPending);
        if (!request) return;
        const observationStarted = performance.now();
        const [liveStatusRes, healthRes, modelsRes, capabilitiesRes, envRes] = await Promise.allSettled([
            axios.get('/api/system/live-status', { signal: request.signal, timeout: 15000 }),
            axios.get('/api/system/health', { signal: request.signal, timeout: 15000 }),
            axios.get('/api/local-ai/models', { signal: request.signal, timeout: 15000 }),
            axios.get('/api/local-ai/capabilities', { signal: request.signal, timeout: 15000 }),
            axios.get('/api/config/env', { signal: request.signal, timeout: 15000 })
        ]);

        if (!request.isCurrent()) return;
        const current = latestLive.current;
        const currentComponent = current.snapshot?.components?.local_ai_server || current.snapshot?.local_ai_server;
        const httpSnapshot = liveStatusRes.status === 'fulfilled' ? liveStatusRes.value.data : null;
        const rawComponent = httpSnapshot?.components?.local_ai_server || httpSnapshot?.local_ai_server;
        const httpComponent = rawComponent ? {...rawComponent, details: agePipelineUsage(rawComponent.details || {}, performance.now() - observationStarted)} : null;
        // Select the newest usable component before checking freshness. If that
        // observation is stale, use health rather than resurrecting an older snapshot.
        const streamHasStatus = !!currentComponent &&
            ['ready', 'degraded', 'error', 'unreachable'].includes(currentComponent.state);
        const httpObservation = {...httpSnapshot, observed_at_monotonic_ms: observationStarted};
        const useStream = current.usable && streamHasStatus && current.snapshot &&
            compareLiveObservations(current.snapshot, httpObservation) >= 0;
        const observation = useStream ? current.snapshot! : httpObservation;
        const component = useStream ? currentComponent : httpComponent;
        const superseded = acceptedObservation.current && compareLiveObservations(observation, acceptedObservation.current) < 0;
        if (!superseded) acceptedObservation.current = observation;
        // On disconnect keep the direct health fallback, but never replay older proof.
        const hydratedFromStatus = superseded ? current.usable : applyLocalAILiveStatus(component);

        if (!hydratedFromStatus && healthRes.status === 'fulfilled') {
            const localAI = healthRes.value.data?.local_ai_server;
            if (localAI?.status === 'connected') {
                hydrateLocalAIStatus({...localAI.details, pipeline_llm: null}, 'connected');
            } else {
                setServerStatus('error');
                setRuntimeGpu(null);
                setRuntimeMode(null);
                setPipelineLLM(null);
            }
        } else if (!hydratedFromStatus) {
            setServerStatus('error');
            setRuntimeGpu(null);
            setRuntimeMode(null);
            setPipelineLLM(null);
        }

        if (modelsRes.status === 'fulfilled' && modelsRes.value.data) {
            setAvailableModels(modelsRes.value.data);
        }
        if (capabilitiesRes.status === 'fulfilled' && capabilitiesRes.value.data) {
            setCapabilities(capabilitiesRes.value.data);
        }
        if (envRes.status === 'fulfilled' && envRes.value.data) {
            setEnvConfig(envStrings(envRes.value.data || {}));
        }
        request.finish();
    }, [beginRead, applyLocalAILiveStatus, hydrateLocalAIStatus]);

    // Handle model switch
    const handleModelSwitch = async (
        modelType: 'stt' | 'tts' | 'llm',
        backend: string,
        modelPath: string,
        forceIncompatibleApplyRequest = false,
        extra?: Record<string, any>
    ) => {
        const payload: any = {
            model_type: modelType,
            backend: backend,
            model_path: modelPath,
            force_incompatible_apply: forceIncompatibleApplyRequest
        };
        if (extra) {
            Object.assign(payload, extra);
        }
        const response = await axios.post('/api/local-ai/switch', payload);
        const recovery = serviceRecoveryMessage(response.data);
        if (recovery) throw new Error(recovery);
        if (response.data.success === false) {
            throw new Error(response.data.message || 'Failed to switch model');
        }
        return response;
    };

    // Get model name from path
    const getModelName = (path: string) => {
        if (!path) return 'None';
        const parts = path.split('/');
        return parts[parts.length - 1] || path;
    };

    const resolveToolPolicy = () => {
        const configured = String(envConfig['LOCAL_TOOL_CALL_POLICY'] || 'auto').trim().toLowerCase();
        if (configured && configured !== 'auto') return configured;
        const level = String(activeModels?.llm?.tool_capability?.level || '').trim().toLowerCase();
        if (level === 'strict') return 'strict';
        if (level === 'none') return 'off';
        return 'compatible';
    };

    const followDownload = useCallback((owner: object, jobId: string | undefined, label: string) => {
        const isCurrent = () => isMounted() && downloadOwner.current === owner;
        const poll = async () => {
            if (!isCurrent()) return;
            const request = beginRead('download');
            if (!request) return;
            try {
                const res = await axios.get('/api/wizard/local/download-progress', {
                    params: jobId ? { job_id: jobId } : undefined, signal: request.signal, timeout: 15000,
                });
                if (!request.isCurrent() || !isCurrent()) return;
                if (res.data.running) setDownloadProgress({
                    bytes_downloaded: res.data.bytes_downloaded || 0, total_bytes: res.data.total_bytes || 0,
                    percent: res.data.percent || 0, speed_bps: res.data.speed_bps || 0,
                    eta_seconds: res.data.eta_seconds, current_file: res.data.current_file || '',
                });
                if (res.data.completed || res.data.error || !res.data.running) {
                    downloadOwner.current = null;
                    setDownloadingModel(null);
                    setDownloadProgress(null);
                    if (res.data.error) showToast(`Download failed: ${res.data.error}`, 'error');
                    else if (res.data.completed) { showToast(`${label} downloaded successfully!`, 'success', true); void fetchModels(); }
                } else downloadTimer.current = later(poll, 1000);
            } catch {
                if (request.isCurrent() && isCurrent()) downloadTimer.current = later(poll, 2000);
            } finally { request.finish(); }
        };
        void poll();
    }, [isMounted, beginRead, later, showToast, fetchModels]);

    useEffect(() => { void fetchModels(); void fetchActiveModels(); }, [fetchModels, fetchActiveModels]);
    const localAI = liveStatus.snapshot?.components?.local_ai_server || liveStatus.snapshot?.local_ai_server;
    useEffect(() => {
        const observation = liveStatus.snapshot;
        const usable = !liveStatus.error && localAI && ['ready', 'degraded', 'error', 'unreachable'].includes(localAI.state);
        if (usable && observation) {
            if (acceptedObservation.current && compareLiveObservations(observation, acceptedObservation.current) < 0) {
                if (localAI.freshness !== 'fresh' && !liveStatus.loading) void fetchActiveModels(true);
                return;
            }
            acceptedObservation.current = observation;
        }
        if (!usable || !applyLocalAILiveStatus(localAI)) {
            if (!liveStatus.loading) void fetchActiveModels(true);
        }
    }, [localAI, liveStatus.error, liveStatus.loading, applyLocalAILiveStatus, fetchActiveModels]);

    useEffect(() => {
        const owner = {};
        downloadOwner.current = owner;
        const request = beginRead('download');
        if (!request) return;
        void (async () => {
            try {
                const res = await axios.get('/api/wizard/local/download-progress', { signal: request.signal, timeout: 15000 });
                if (!request.isCurrent() || downloadOwner.current !== owner) return;
                if (res.data.running) {
                    setDownloadingModel(res.data.current_file || res.data.job_id || 'active download');
                    setDownloadProgress({
                        bytes_downloaded: res.data.bytes_downloaded || 0,
                        total_bytes: res.data.total_bytes || 0, percent: res.data.percent || 0,
                        speed_bps: res.data.speed_bps || 0, eta_seconds: res.data.eta_seconds,
                        current_file: res.data.current_file || '',
                    });
                    followDownload(owner, res.data.job_id, 'Model');
                } else downloadOwner.current = null;
            } catch { if (downloadOwner.current === owner) downloadOwner.current = null; }
            finally { request.finish(); }
        })();
        return () => { downloadOwner.current = null; clearLater(downloadTimer.current); cancelRead('download'); };
    }, [beginRead, cancelRead, clearLater, followDownload]);

    const downloadSubmitting = useRef(false);
    const handleDownload = async (model: ModelInfo, type: 'stt' | 'tts' | 'llm') => {
        if (downloadSubmitting.current || downloadingModel || !isMounted()) return;
        if (!model.download_url) { showToast('This model requires an API key and cannot be downloaded', 'error'); return; }
        downloadSubmitting.current = true;
        const owner = {};
        downloadOwner.current = owner;
        cancelRead('download');
        clearLater(downloadTimer.current);
        const isCurrent = () => isMounted() && downloadOwner.current === owner;
        setDownloadingModel(model.id);
        setDownloadProgress(null);
        try {
            const res = await axios.post('/api/wizard/local/download-model', {
                model_id: model.id, type, download_url: model.download_url, model_path: model.model_path,
                config_url: model.config_url, voice_files: model.voice_files, vocoder_url: model.vocoder_url,
                expected_sha256: model.expected_sha256,
            });
            if (!isCurrent()) return;
            if (res.data?.disk_warning) showToast(res.data.disk_warning, 'warning');
            showToast(`Started downloading ${model.name}`, 'success');
            downloadTimer.current = later(() => followDownload(owner, res.data?.job_id, model.name), 500);
        } catch (error: any) {
            if (isCurrent()) {
                showToast(`Failed to start download: ${error.response?.data?.detail || error.response?.data?.message || error.message || 'Unknown error'}`, 'error');
                downloadOwner.current = null;
                setDownloadingModel(null);
                setDownloadProgress(null);
            }
        } finally { downloadSubmitting.current = false; }
    };

    const handleDelete = async (model: InstalledModel) => {
        const confirmed = await confirm({
            title: 'Delete Model?',
            description: `Are you sure you want to delete "${model.name}"? This cannot be undone.`,
            impact: { containers: [], callsInProgress: serverStats?.calls ?? null, downtime: 'None' },
            confirmText: 'Delete',
            variant: 'destructive'
        });
        if (!confirmed || !isMounted()) return;

        setDeletingModel(model.name);
        try {
            await axios.delete('/api/local-ai/models', {
                data: { model_path: model.path, type: model.type }
            });
            showToast(`${model.name} deleted successfully`, 'success');
            fetchModels();
        } catch (err: any) {
            const message = err.response?.data?.detail || err.message || 'Unknown error';
            showToast(`Failed to delete model: ${message}`, 'error');
        } finally {
            setDeletingModel(null);
        }
    };

    const modelKey = (value: string) => {
        const parts = (value || '').trim().split('/').filter(Boolean);
        return (parts[parts.length - 1] || '').trim();
    };
    const isModelInstalled = (modelPath: string) => {
        const key = modelKey(modelPath);
        return !!key && installedModels.some(m => modelKey(m.path) === key);
    };

    const isTruthy = (value: string | undefined | null): boolean => {
        const raw = (value || '').trim().toLowerCase();
        return ['1', 'true', 'yes', 'on'].includes(raw);
    };

    const parseSelection = (value: string | undefined): { backend: string; modelPath: string } => {
        if (!value) return { backend: '', modelPath: '' };
        const [backend, ...pathParts] = value.split(':');
        return { backend, modelPath: pathParts.join(':') };
    };

    const gpuDetected = isTruthy(envConfig.GPU_AVAILABLE);
    // Effective device for compatibility gating: prefer pending selection
    // over persisted env, so the new dropdown's CUDA picks are caught
    // client-side instead of failing after the long apply flow.
    const fasterWhisperDevice = (pendingSttExtra.device || envConfig.FASTER_WHISPER_DEVICE || 'cpu').trim().toLowerCase();
    const melottsDevice = (envConfig.MELOTTS_DEVICE || 'cpu').trim().toLowerCase();
    const runtimeGpuKnown = runtimeGpu !== null && typeof runtimeGpu.runtime_detected === 'boolean';
    const runtimeGpuDetected = runtimeGpu?.runtime_detected === true;
    const runtimeGpuUsable = runtimeGpu?.runtime_usable === true;
    const configuredSenseVoiceLanguage = (envConfig.SHERPA_SENSE_VOICE_LANGUAGE || 'auto').trim().toLowerCase();
    const senseVoiceLanguage = pendingSttExtra.sherpa_sense_voice_language
        ?? activeModels?.stt.sherpa_sense_voice_language
        ?? (['auto', 'zh', 'en', 'ja', 'ko', 'yue'].includes(configuredSenseVoiceLanguage) ? configuredSenseVoiceLanguage : 'auto');
    const senseVoiceItn = pendingSttExtra.sherpa_sense_voice_use_itn
        ?? activeModels?.stt.sherpa_sense_voice_use_itn
        ?? !['0', 'false', 'no', 'n', 'off'].includes((envConfig.SHERPA_SENSE_VOICE_USE_ITN || 'true').trim().toLowerCase());
    const currentFillerAudio = isTruthy(envConfig.LOCAL_ENABLE_FILLER_AUDIO);
    const currentStreamingOverlap = isTruthy(envConfig.LOCAL_LLM_STREAMING_TTS_OVERLAP ?? 'true');
    const hasPendingModelChanges = Object.keys(pendingChanges).length > 0;
    const hasPendingLlmTuningChanges = Object.keys(pendingLlmConfig).length > 0;
    const hasPendingRuntimeChanges = Object.keys(pendingRuntimeConfig).length > 0;
    const hasPendingApplyChanges = hasPendingModelChanges || hasPendingLlmTuningChanges || hasPendingRuntimeChanges;

    const isBackendAvailable = (backend: string | undefined) => {
        const b = (backend || '').trim().toLowerCase();
        if (!b) return true;
        if (b === 'faster_whisper') return !!capabilities?.stt?.faster_whisper?.available;
        if (b === 'whisper_cpp') return !!capabilities?.stt?.whisper_cpp?.available;
        if (b === 'tone') return !!capabilities?.stt?.tone?.available;
        if (b === 'kroko') return true; // cloud always available; embedded availability is checked separately at apply time
        if (b === 'vosk') return true;
        if (b === 'sherpa') return true;
        return true;
    };

    const getCompatibilityIssues = (changes: { stt?: string; tts?: string; llm?: string }): CompatibilityIssue[] => {
        const issues: CompatibilityIssue[] = [];
        const sttSel = parseSelection(changes.stt);
        const ttsSel = parseSelection(changes.tts);

        if (sttSel.backend === 'faster_whisper' && capabilities && !capabilities.stt?.faster_whisper?.available) {
            issues.push({
                key: 'fw_rebuild',
                message: 'Faster-Whisper is not installed in this Local AI image. Full container rebuild is required.',
                requiresRebuild: true
            });
        }
        if (sttSel.backend === 'whisper_cpp' && capabilities && !capabilities.stt?.whisper_cpp?.available) {
            issues.push({
                key: 'whispercpp_rebuild',
                message: 'Whisper.cpp is not installed in this Local AI image. Full container rebuild is required.',
                requiresRebuild: true
            });
        }
        if (sttSel.backend === 'tone' && capabilities && !capabilities.stt?.tone?.available) {
            issues.push({
                key: 'tone_rebuild',
                message: 'T-one is not installed in this Local AI image. Full container rebuild is required.',
                requiresRebuild: true
            });
        }
        if (sttSel.backend === 'kroko' && capabilities && !capabilities.stt?.kroko_embedded?.available) {
            issues.push({
                key: 'kroko_rebuild',
                message: 'Kroko embedded binary is not installed in this Local AI image. Rebuild is required. For production hardening, set KROKO_SERVER_SHA256 in Env to pin the downloaded binary.',
                requiresRebuild: true
            });
        }
        if (ttsSel.backend === 'melotts' && capabilities && !capabilities.tts?.melotts?.available) {
            issues.push({
                key: 'melotts_rebuild',
                message: 'MeloTTS is not installed in this Local AI image. Full container rebuild is required.',
                requiresRebuild: true
            });
        }
        if (ttsSel.backend === 'silero' && capabilities && !capabilities.tts?.silero?.available) {
            issues.push({
                key: 'silero_rebuild',
                message: 'Silero TTS is not installed in this Local AI image. Full container rebuild with INCLUDE_SILERO=true is required.',
                requiresRebuild: true
            });
        }
        if (!gpuDetected && sttSel.backend === 'faster_whisper' && fasterWhisperDevice === 'cuda') {
            issues.push({
                key: 'fw_cuda_without_gpu',
                message: 'FASTER_WHISPER_DEVICE is set to CUDA but preflight reports no GPU. Use CPU in Env page unless forcing this config.',
                requiresRebuild: false
            });
        }
        if (!gpuDetected && ttsSel.backend === 'melotts' && melottsDevice === 'cuda') {
            issues.push({
                key: 'melotts_cuda_without_gpu',
                message: 'MELOTTS_DEVICE is set to CUDA but preflight reports no GPU. Use CPU in Env page unless forcing this config.',
                requiresRebuild: false
            });
        }
        if (runtimeGpuKnown && !runtimeGpuUsable && sttSel.backend === 'faster_whisper' && fasterWhisperDevice === 'cuda') {
            issues.push({
                key: 'fw_cuda_runtime_unavailable',
                message: `Runtime GPU is unavailable in local_ai_server${runtimeGpu?.error ? ` (${runtimeGpu.error})` : ''}. Faster-Whisper on CUDA is likely to fail.`,
                requiresRebuild: false
            });
        }
        if (runtimeGpuKnown && !runtimeGpuUsable && ttsSel.backend === 'melotts' && melottsDevice === 'cuda') {
            issues.push({
                key: 'melotts_cuda_runtime_unavailable',
                message: `Runtime GPU is unavailable in local_ai_server${runtimeGpu?.error ? ` (${runtimeGpu.error})` : ''}. MeloTTS on CUDA is likely to fail.`,
                requiresRebuild: false
            });
        }

        return issues;
    };

    const compatibilityIssues = getCompatibilityIssues(pendingChanges);
    const requiresRebuild = {
        fasterWhisper: compatibilityIssues.some(issue => issue.key === 'fw_rebuild'),
        meloTts: compatibilityIssues.some(issue => issue.key === 'melotts_rebuild'),
        krokoEmbedded: compatibilityIssues.some(issue => issue.key === 'kroko_rebuild'),
        whisperCpp: compatibilityIssues.some(issue => issue.key === 'whispercpp_rebuild'),
        tone: compatibilityIssues.some(issue => issue.key === 'tone_rebuild'),
        silero: compatibilityIssues.some(issue => issue.key === 'silero_rebuild')
    };
    const requiresAnyRebuild = requiresRebuild.fasterWhisper || requiresRebuild.whisperCpp || requiresRebuild.tone || requiresRebuild.meloTts || requiresRebuild.krokoEmbedded || requiresRebuild.silero;

    const applyPendingChanges = async () => {
        if (!hasPendingApplyChanges) return;
        if (compatibilityIssues.length > 0 && !forceIncompatibleApply) {
            showToast('Resolve compatibility warnings or enable force apply.', 'warning');
            return;
        }

        setRestarting(true);
        const startTime = Date.now();
        const progressTimer = every(() => {
            setApplyProgress(prev => {
                if (!prev) return prev;
                return { ...prev, elapsedSeconds: Math.max(0, Math.floor((Date.now() - prev.startedAt) / 1000)) };
            });
        }, 1000);

        const updateApplyProgress = (
            phase: ApplyProgressState['phase'],
            percent: number,
            message: string,
            detail?: string
        ) => {
            setApplyProgress(prev => {
                const details = detail
                    ? [...(prev?.details || []), detail].slice(-6)
                    : (prev?.details || []);
                return {
                    phase,
                    percent,
                    message,
                    startedAt: prev?.startedAt || startTime,
                    elapsedSeconds: Math.max(0, Math.floor((Date.now() - startTime) / 1000)),
                    details,
                };
            });
        };

        updateApplyProgress('preparing', 5, 'Validating local model changes...', 'Starting apply flow');
        try {
            const remainingChanges = { ...pendingChanges };

            if (requiresAnyRebuild && forceIncompatibleApply) {
                updateApplyProgress('rebuilding', 20, 'Rebuilding local_ai_server image (this can take several minutes)...', 'Triggered forced rebuild for missing backends');
                const sttSel = parseSelection(remainingChanges.stt);
                const ttsSel = parseSelection(remainingChanges.tts);

                // For Silero, parse speaker and model_id from the synthetic path "silero:<speaker>:<model_id>"
                let sileroSpeaker: string | undefined;
                let sileroLanguage: string | undefined;
                let sileroModelId: string | undefined;
                if (ttsSel.backend === 'silero' && ttsSel.modelPath) {
                    const parts = ttsSel.modelPath.split(':');
                    sileroSpeaker = parts[0];
                    sileroModelId = parts[1];
                    // Derive language from model_id: v3_1_ru -> ru, v3_en -> en, etc.
                    const modelIdParts = (sileroModelId || '').split('_');
                    sileroLanguage = modelIdParts[modelIdParts.length - 1];
                }

                const rebuildRes = await axios.post('/api/local-ai/rebuild', {
                    include_faster_whisper: requiresRebuild.fasterWhisper,
                    include_whisper_cpp: requiresRebuild.whisperCpp,
                    include_tone: requiresRebuild.tone,
                    include_melotts: requiresRebuild.meloTts,
                    include_kroko_embedded: requiresRebuild.krokoEmbedded,
                    include_silero: requiresRebuild.silero,
                    stt_backend: sttSel.backend || undefined,
                    stt_model: sttSel.modelPath || undefined,
                    tts_backend: ttsSel.backend || undefined,
                    tts_voice: (() => {
                        if (!ttsSel.backend) return undefined;
                        if (ttsSel.backend === 'kokoro') {
                            return (envConfig.KOKORO_VOICE || 'af_heart').trim();
                        }
                        if (ttsSel.backend === 'silero') {
                            return sileroSpeaker || undefined;
                        }
                        return ttsSel.modelPath || undefined;
                    })(),
                    silero_speaker: sileroSpeaker,
                    silero_language: sileroLanguage,
                    silero_model_id: sileroModelId,
                });

                if (showServiceRecovery(rebuildRes.data)) {
                    updateApplyProgress('error', 72, 'Changes were not applied', rebuildRes.data?.message);
                    return;
                }
                if (!rebuildRes.data?.success) {
                    throw new Error(rebuildRes.data?.message || 'Local AI rebuild failed.');
                }
                updateApplyProgress('restarting', 72, 'Rebuild complete. Restarting Local AI service...', rebuildRes.data?.message || 'Rebuild completed');
                showToast(rebuildRes.data?.message || 'Local AI rebuild completed.', 'success', true);

                if (requiresRebuild.fasterWhisper) delete remainingChanges.stt;
                if (requiresRebuild.meloTts || requiresRebuild.silero) delete remainingChanges.tts;
            }

            // Apply LLM changes (model and/or tuning) in one request to avoid multiple reloads.
            if (remainingChanges.llm || hasPendingLlmTuningChanges || hasPendingRuntimeChanges) {
                updateApplyProgress('switching', 82, 'Applying LLM changes...', 'Sending LLM switch request');

                // Auto-set chat_format from catalog when switching LLM model
                if (remainingChanges.llm && availableModels?.llm) {
                    const matchedModel = (availableModels.llm as any[]).find(
                        (m: any) => m.model_path === remainingChanges.llm || m.path === remainingChanges.llm || m.id === remainingChanges.llm
                    );
                    const catalogChatFormat = matchedModel?.chat_format || '';
                    try {
                        const { data } = await axios.get('/api/config/env');
                        if (!isSecretMarker(data?.LOCAL_LLM_CHAT_FORMAT)) {
                            await axios.post('/api/config/env', { LOCAL_LLM_CHAT_FORMAT: catalogChatFormat });
                            updateApplyProgress('switching', 84, 'Applying LLM changes...', `Chat format auto-set to: ${catalogChatFormat || '(legacy)'}`);
                        }
                    } catch (envErr) {
                        console.warn('Failed to auto-set LOCAL_LLM_CHAT_FORMAT', envErr);
                    }
                }

                const llmResponse = await axios.post('/api/local-ai/switch', {
                    model_type: 'llm',
                    model_path: remainingChanges.llm || undefined,
                    llm_context: pendingLlmConfig.context || undefined,
                    llm_max_tokens: pendingLlmConfig.max_tokens || undefined,
                    enable_filler_audio: pendingRuntimeConfig.enable_filler_audio,
                    llm_streaming_tts_overlap: pendingRuntimeConfig.llm_streaming_tts_overlap,
                    force_incompatible_apply: forceIncompatibleApply
                });
                const recovery = serviceRecoveryMessage(llmResponse.data);
                if (recovery) throw new Error(recovery);
                if (llmResponse.data.success === false) {
                    throw new Error(llmResponse.data.message || 'Failed to switch LLM');
                }
                delete remainingChanges.llm;
            }

            for (const [type, value] of Object.entries(remainingChanges)) {
                if (!value) continue;
                updateApplyProgress('switching', 88, `Applying ${type.toUpperCase()} change...`, `Switching ${type} backend/model`);
                const [backend, ...pathParts] = value.split(':');
                const extra: Record<string, any> = {};
                if (type === 'stt') {
                    if (backend === 'faster_whisper') {
                        if (pendingSttExtra.language) extra.faster_whisper_language = pendingSttExtra.language;
                        if (pendingSttExtra.device) extra.faster_whisper_device = pendingSttExtra.device;
                        if (pendingSttExtra.compute_type) extra.faster_whisper_compute_type = pendingSttExtra.compute_type;
                    } else if (backend === 'whisper_cpp' && pendingSttExtra.language) {
                        extra.whisper_cpp_language = pendingSttExtra.language;
                    } else if (backend === 'sherpa') {
                        if (pendingSttExtra.sherpa_model_type) extra.sherpa_model_type = pendingSttExtra.sherpa_model_type;
                        if (pendingSttExtra.sherpa_vad_model_path) extra.sherpa_vad_model_path = pendingSttExtra.sherpa_vad_model_path;
                        const modelPath = pathParts.join(':');
                        if (pendingSttExtra.sherpa_sense_voice_language !== undefined || pendingSttExtra.sherpa_sense_voice_use_itn !== undefined || isSenseVoicePath(modelPath) || activeModels?.stt.sherpa_model_family === 'sense_voice') {
                            extra.sherpa_sense_voice_language = senseVoiceLanguage;
                            extra.sherpa_sense_voice_use_itn = senseVoiceItn;
                        }
                    } else if (backend === 'tone') {
                        if (pendingSttExtra.tone_decoder_type) extra.tone_decoder_type = pendingSttExtra.tone_decoder_type;
                        if (pendingSttExtra.tone_kenlm_path) extra.tone_kenlm_path = pendingSttExtra.tone_kenlm_path;
                    }
                }
                if (type === 'tts' && backend === 'silero') {
                    // Parse Silero fields from synthetic path "speaker:model_id"
                    const silParts = pathParts.join(':').split(':');
                    extra.silero_speaker = silParts[0];
                    extra.silero_model_id = silParts[1];
                    // Derive language from model_id: v3_1_ru -> ru, v3_en -> en
                    const midParts = (silParts[1] || '').split('_');
                    extra.silero_language = midParts[midParts.length - 1];
                }
                await handleModelSwitch(type as 'stt' | 'tts', backend, pathParts.join(':'), forceIncompatibleApply, Object.keys(extra).length > 0 ? extra : undefined);
            }

            showToast(requiresAnyRebuild ? 'Compatibility override applied. Local AI has been rebuilt/restarted.' : 'Model switch requested. Server will restart.', 'success', true);
            setPendingChanges({});
            setPendingSttExtra({});
            setPendingLlmConfig({});
            setPendingRuntimeConfig({});
            setForceIncompatibleApply(false);
            updateApplyProgress('verifying', 95, 'Waiting for Local AI to come back online...', 'Refreshing active model status');
            later(() => {
                fetchActiveModels();
                updateApplyProgress('done', 100, 'Changes submitted. Check live model status above.', 'Readiness is reported separately by Local AI status');
                later(() => setApplyProgress(null), 2000);
                setRestarting(false);
                clearEvery(progressTimer);
            }, 15000);
        } catch (err: any) {
            const errorMsg = err.response?.data?.detail || err.response?.data?.message || err.message || 'Failed to apply changes';
            updateApplyProgress('error', 100, 'Apply failed.', errorMsg);
            showToast(`Failed to apply changes: ${err.response?.data?.detail || err.response?.data?.message || err.message}`, 'error');
            setRestarting(false);
            clearEvery(progressTimer);
        }
    };


    // B2: fit verdicts for the library type in view (also feeds Model storage free space).
    const fetchFit = useCallback(async (type: ModelType) => {
        try {
            const res = await axios.get('/api/local-ai/catalog/fit', { params: { type }, timeout: 20000 });
            if (isMounted()) setCatalogFit(res.data && Array.isArray(res.data.models) ? res.data : null);
        } catch {
            if (isMounted()) setCatalogFit(null);
        }
    }, [isMounted]);

    // B2 download jobs; only model jobs are kept (bulk/script jobs carry other ids).
    const fetchDownloads = useCallback(async () => {
        try {
            const res = await axios.get('/api/local-ai/downloads', { timeout: 10000 });
            if (isMounted()) setModelDownloads(Array.isArray(res.data?.downloads) ? res.data.downloads : []);
        } catch { /* keep the last known list */ }
    }, [isMounted]);

    // B1: local_ai_server container CPU/RAM, host cores and calls in progress.
    const fetchServerStats = useCallback(async () => {
        try {
            const { data } = await axios.get('/api/system/docker/overview', { timeout: 30000 });
            const row = (data?.containers || []).find((c: any) => c.name === 'local_ai_server');
            if (isMounted()) setServerStats({
                cpu: row?.stats_available ? row.cpu_percent : null, memory: row?.stats_available ? row.memory_bytes : null,
                cores: data?.host?.cpu_count ?? null, calls: data?.calls_in_progress_known ? data.calls_in_progress : null,
            });
        } catch {
            if (isMounted()) setServerStats(null);
        }
    }, [isMounted]);

    useEffect(() => { void fetchFit(fitType); }, [fetchFit, fitType]);
    useEffect(() => { void fetchServerStats(); }, [fetchServerStats]);
    const downloadsActive = !!downloadingModel || modelDownloads.some(d => d.state === 'downloading' || d.state === 'queued');
    useEffect(() => {
        void fetchDownloads();
        if (!downloadsActive) return;
        const timer = every(() => { void fetchDownloads(); }, 2000);
        return () => clearEvery(timer);
    }, [fetchDownloads, downloadsActive, every, clearEvery]);

    const refreshAll = () => { void fetchModels(); void fetchActiveModels(); void fetchFit(fitType); void fetchDownloads(); void fetchServerStats(); };

    const restartLocalAI = async () => {
        const confirmed = await confirm({
            title: 'Restart local AI server?',
            description: 'Local models stop until it is back; calls using local STT, LLM or TTS fail meanwhile. The container is recreated so .env changes are read again.',
            impact: { containers: ['local_ai_server'], callsInProgress: serverStats?.calls ?? null, downtime: 'About a minute, longer while large models load' },
            confirmText: 'Restart',
            variant: 'destructive',
        });
        if (!confirmed || !isMounted()) return;
        setRestarting(true);
        // recreate=true so env_file (.env) changes are applied (MED-R2); a plain restart does NOT re-read .env.
        axios.post('/api/system/containers/local_ai_server/restart?recreate=true')
            .then(response => {
                if (showServiceRecovery(response.data)) { setRestarting(false); return; }
                later(() => { fetchActiveModels(); setRestarting(false); }, 5000);
            })
            .catch(() => setRestarting(false));
    };

    const needsBackend = (model: ModelInfo, type: ModelType) => !!model.auto_download && !model.download_url
        && (type === 'tts' ? !isModelInstalled(model.model_path || '') : type === 'stt' && !isBackendAvailable(model.backend));

    const enableBackend = (model: ModelInfo, type: ModelType) => {
        const backend = model.backend || (type === 'tts' ? 'melotts' : 'faster_whisper');
        const names: Record<string, string> = { faster_whisper: 'Faster Whisper', whisper_cpp: 'Whisper.cpp', melotts: 'MeloTTS', kokoro: 'Kokoro' };
        const seconds: Record<string, number> = { whisper_cpp: 240, melotts: 300 };
        openRebuildDialog(backend, names[backend] || model.backend || 'Backend', seconds[backend] ?? 180);
    };

    const loadOf = (engine: LoadEngine) => loadState(engine, { serverStatus, runtimeMode, models: activeModels, llmNotUsed: !!pipelineLLM });
    const sttName = activeModels ? activeModels.stt.display || getModelName(activeModels.stt.path) : '';
    const llmName = activeModels ? activeModels.llm.display || getModelName(activeModels.llm.path) : '';
    const ttsName = activeModels ? activeModels.tts.display || getModelName(activeModels.tts.path) : '';
    const activePaths = activeModels ? [activeModels.stt.path, activeModels.tts.path, activeModels.llm.path].filter(Boolean) : [];
    const onGpu = runtimeGpuKnown ? runtimeGpuUsable : gpuDetected;
    const device = onGpu ? 'GPU' : 'CPU';
    const serverLabel = serverStatus === 'connected' ? 'Local AI server reachable' : serverStatus === 'degraded' ? 'Local AI server degraded' : serverStatus === 'error' ? 'Local AI server unreachable' : 'Checking local AI server';
    const loadedFact = (engine: LoadEngine) => `${engine.toUpperCase()} ${loadOf(engine).label.toLowerCase()}`;
    const headerFacts = [device, gpuDetected || runtimeGpuDetected ? 'GPU' : 'no GPU', loadedFact('stt'), loadedFact('llm'), loadedFact('tts')];
    const installedCount = (type: ModelType) => installedModels.filter(m => m.type === type).length;
    const installedMb = installedModels.reduce((sum, m) => sum + (m.size_mb || 0), 0);
    const probe = runtimeGpuKnown
        ? `Runtime probe: ${runtimeGpuUsable ? 'GPU usable' : 'GPU not usable'}${runtimeGpu?.source ? ` via ${runtimeGpu.source}` : ''}${runtimeGpu?.error ? ` · ${runtimeGpu.error}` : ''}`
        : serverStatus === 'error' ? 'The server did not answer the health check.' : 'Runtime probe did not report GPU details.';

    const statusWord = serverStatus === 'connected' ? 'Reachable' : serverStatus === 'degraded' ? 'Degraded' : serverStatus === 'error' ? 'Unreachable' : '…';
    const loadBadge = (engine: LoadEngine) => { const state = loadOf(engine); return <StatusBadge tone={state.tone}>{state.label}</StatusBadge>; };
    const loadedRow = (engine: LoadEngine, name: string) => <div key={engine} className="flex items-center justify-between gap-3">
        <span className="text-muted-foreground">{engine.toUpperCase()}</span>
        <span className="flex min-w-0 items-center gap-2"><span className="min-w-0 truncate font-medium">{name}</span>{loadBadge(engine)}</span></div>;
    const cards = <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
        <SummaryCard title="Server" meta="Local AI server" footnote={probe}>
            <Figure className="mt-3" value={<span className={serverStatus === 'degraded' ? 'text-brand-text' : serverStatus === 'error' ? 'text-danger' : undefined}>{statusWord}</span>} caption="Status"/>
            <div className="mt-3 flex flex-wrap gap-1.5">
                {serverStatus === 'degraded' && <StatusBadge>Reachable</StatusBadge>}
                {checkedAt && <StatusBadge>{`Checked ${relativeTime(new Date(checkedAt).toISOString())}`}</StatusBadge>}
            </div>
        </SummaryCard>
        <SummaryCard title="Hardware" meta="Where models run" footnote="CPU and RAM are the local_ai_server container's, from Docker stats.">
            <div className="mt-3 flex flex-wrap gap-6">
                <Figure value={device} caption="Device"/>
                <Figure value={serverStats?.cpu != null ? `${serverStats.cpu}%` : '—'} caption="CPU use"/>
                <Figure value={serverStats?.memory != null ? formatBytes(serverStats.memory) : '—'} caption="RAM"/>
            </div>
            <div className="mt-3 flex flex-wrap gap-1.5">
                <StatusBadge tone={gpuDetected || runtimeGpuDetected ? 'neutral' : 'abandoned'}>{gpuDetected || runtimeGpuDetected ? 'GPU detected' : 'No GPU detected'}</StatusBadge>
                {!onGpu && <StatusBadge tone="failed">LLM not recommended on CPU</StatusBadge>}
                {serverStats?.cores ? <StatusBadge>{`${serverStats.cores} cores`}</StatusBadge> : null}
            </div>
        </SummaryCard>
        <SummaryCard title="Loaded models" meta="Ready for calls" footnote="Change the active model on the Runtime tab.">
            <div className="mt-3 space-y-1.5 text-sm">
                {loadedRow('stt', sttName)}
                {loadedRow('llm', llmName)}
                {loadedRow('tts', ttsName)}
            </div>
        </SummaryCard>
        <SummaryCard title="Model storage" meta="On this server" footnote={downloadingModel
            ? <span role="status">Downloading {downloadProgress?.current_file || downloadingModel} · <span>{downloadProgress && downloadProgress.total_bytes > 0 ? `${downloadProgress.percent}%` : 'starting'}</span></span>
            : 'Delete unused models from the Model library.'}>
            <div className="mt-3 flex flex-wrap gap-6">
                <Figure value={installedModels.length} caption="Installed"/>
                <Figure value={formatBytes(installedMb * 1024 * 1024)} caption="On disk"/>
                <Figure value={catalogFit?.free_disk_bytes != null ? formatBytes(catalogFit.free_disk_bytes) : '—'} caption="Free"/>
            </div>
            <div className="mt-3 flex flex-wrap gap-1.5">
                {(['tts', 'stt', 'llm'] as const).map(type => <StatusBadge key={type}>{`${installedCount(type)} ${type.toUpperCase()}`}</StatusBadge>)}
            </div>
        </SummaryCard>
    </div>;

    return (
        <>
            <div className="space-y-6">
                <PageHeader
                    title="Models"
                    description="Local AI server"
                    readiness={{ label: serverLabel, facts: headerFacts, ready: serverStatus === 'loading' ? undefined : serverStatus === 'connected' }}
                    actions={<>
                        <Link to="/env" className={headerButton}>Configure</Link>
                        <button type="button" onClick={() => void restartLocalAI()} disabled={restarting} className={headerButton}>
                            {restarting ? 'Restarting…' : 'Restart local AI server'}
                        </button>
                        <Link to="/logs?container=local_ai_server" className={headerButton}>View logs</Link>
                        <button type="button" onClick={refreshAll} disabled={loading} className={headerButton}>Refresh</button>
                    </>}
                />

                {cards}

                <TabStrip tabs={MODEL_TABS} label="Models sections" />

                {pageTab === 'runtime' && <div className="space-y-6">
                    <section aria-label="Local AI runtime" className="rounded-lg border border-border bg-card">
                    {(serverStatus === 'connected' || serverStatus === 'degraded') && activeModels && (
                        <div className="p-4 space-y-4">
                            {serverStatus === 'degraded' && (
                                <div className="p-3 rounded-md border border-yellow-500/40 bg-yellow-500/10 text-xs text-yellow-700 dark:text-yellow-300">
                                    Local AI Server is reachable but degraded. Model controls remain available; check unloaded models and runtime warnings before using local STT, LLM, or TTS in calls.
                                </div>
                            )}
                            {/* The runtime probe line is shown on the Server card. */}
                            {!gpuDetected && (fasterWhisperDevice === 'cuda' || melottsDevice === 'cuda') && (
                                <div className="p-3 rounded-md border border-amber-500/40 bg-amber-500/10 text-xs text-amber-700 dark:text-amber-300">
                                    CUDA device is configured for Local AI while preflight reports no GPU. This can cause degraded startup. Update device settings in <Link to="/env" className="underline">Env</Link> or force apply changes knowingly.
                                </div>
                            )}
                            {runtimeGpuKnown && !runtimeGpuUsable && (fasterWhisperDevice === 'cuda' || melottsDevice === 'cuda') && (
                                <div className="p-3 rounded-md border border-amber-500/40 bg-amber-500/10 text-xs text-amber-700 dark:text-amber-300">
                                    Runtime probe reports GPU unavailable in local_ai_server{runtimeGpu?.error ? ` (${runtimeGpu.error})` : ''}. CUDA-based STT/TTS may fail until runtime GPU is fixed.
                                </div>
                            )}
                            <div className="space-y-4">
                                {/* STT Model */}
                                <section aria-labelledby="runtime-stt" className="rounded-xl border border-border bg-surface-1 p-5">
                                    <h3 id="runtime-stt" className="mb-3 flex flex-wrap items-center gap-2 font-semibold">STT{loadBadge('stt')}</h3>
                                    <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                                    <div className="min-w-0">
                                    <Field label="Model" help={<>
                                                    <strong>STT</strong> — speech-to-text engine currently loaded by the Local AI Server.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li><code>faster_whisper</code> — accurate, multilingual; needs more RAM.</li>
                                                        <li><code>whisper_cpp</code> — smaller CPU footprint.</li>
                                                        <li><code>sherpa</code> — streaming, low latency.</li>
                                                        <li><code>tone</code> — Russian-specialized.</li>
                                                    </ul>
                                                </>}>
                                    <Select
                                        className="text-xs border-border"
                                        value={pendingChanges.stt || `${activeModels.stt.backend}:${activeModels.stt.path}`}
                                        onChange={(e) => {
                                            const val = e.target.value;
                                            setPendingChanges(prev => ({ ...prev, stt: val }));
                                        }}
                                        disabled={restarting}
                                    >
                                        {availableModels?.stt && Object.entries(availableModels.stt).map(([backend, models]) => (
                                            backend === 'faster_whisper' ? null : (
                                                <optgroup key={backend} label={backend.charAt(0).toUpperCase() + backend.slice(1)}>
                                                    {models.map((m: any) => (
                                                        <option key={m.path} value={`${backend}:${m.path}`}>{m.name}</option>
                                                    ))}
                                                </optgroup>
                                            )
                                        ))}
                                        {!availableModels?.stt?.tone && (
                                            <optgroup label="T-one">
                                                <option value="tone:/app/models/stt/t-one">
                                                    T-one Russian {!capabilities?.stt?.tone?.available ? '(requires rebuild)' : ''}
                                                </option>
                                            </optgroup>
                                        )}
                                        <optgroup label="Faster Whisper">
                                            {/* An unlisted value makes the browser show the first option instead. */}
                                            {activeModels.stt.backend === 'faster_whisper' && activeModels.stt.path && !['tiny.en', 'tiny', 'base', 'small', 'medium'].includes(activeModels.stt.path) && (
                                                <option value={`faster_whisper:${activeModels.stt.path}`}>Whisper {activeModels.stt.path}</option>
                                            )}
                                            <option value="faster_whisper:tiny.en">
                                                Whisper Tiny English (CPU demo) {!capabilities?.stt?.faster_whisper?.available ? '(requires rebuild)' : ''}
                                            </option>
                                            <option value="faster_whisper:tiny">Whisper Tiny</option>
                                            <option value="faster_whisper:base">
                                                Whisper Base
                                            </option>
                                            <option value="faster_whisper:small">Whisper Small</option>
                                            <option value="faster_whisper:medium">Whisper Medium</option>
                                        </optgroup>
                                    </Select>
                                    </Field>
                                    <div className="mt-2 text-xs text-muted-foreground truncate" title={activeModels.stt.display || activeModels.stt.path}>
                                        {activeModels.stt.display || getModelName(activeModels.stt.path)}
                                    </div>
                                    {activeModels.stt.language && (
                                        <div className="mt-1 text-xs text-muted-foreground">
                                            Language: <span className="font-medium">{activeModels.stt.language}</span>
                                        </div>
                                    )}
                                    </div>
                                    <div className="min-w-0 md:col-span-2">
                                    {/* Language / mode quick-switch for STT backends that support it */}
                                    {(() => {
                                        const selectedStt = pendingChanges.stt || `${activeModels.stt.backend}:${activeModels.stt.path}`;
                                        const selectedBackend = selectedStt.split(':')[0];
                                        if (selectedBackend === 'faster_whisper' || selectedBackend === 'whisper_cpp') {
                                            return (
                                                <div className="mt-2 space-y-2">
                                                    <Field
                                                        label="Language (ISO 639-1)"
                                                        help={
                                                            <>
                                                                <strong>Language</strong> — ISO 639-1 code passed to Whisper to skip auto-detection.
                                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                    <li>Faster startup, more reliable transcription.</li>
                                                                    <li>Examples: <code>en</code>, <code>es</code>, <code>fr</code>, <code>ru</code>.</li>
                                                                </ul>
                                                            </>
                                                        }
                                                    >
                                                        <TextInput
                                                            type="text"
                                                            className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.language ? 'border-yellow-500' : 'border-border'}`}
                                                            value={pendingSttExtra.language ?? (activeModels.stt.language || 'en')}
                                                            onChange={(e) => {
                                                                const lang = e.target.value.trim().toLowerCase();
                                                                setPendingSttExtra(prev => ({ ...prev, language: lang }));
                                                                if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                            }}
                                                            placeholder="en"
                                                            disabled={restarting}
                                                        />
                                                    </Field>
                                                    {selectedBackend === 'faster_whisper' && (
                                                        (() => {
                                                            const fwDevice = pendingSttExtra.device ?? activeModels.stt.device ?? envConfig.FASTER_WHISPER_DEVICE ?? 'cpu';
                                                            const fwCompute = pendingSttExtra.compute_type ?? activeModels.stt.compute_type ?? envConfig.FASTER_WHISPER_COMPUTE_TYPE ?? 'int8';
                                                            const cpuDevice = fwDevice === 'cpu';
                                                            return (
                                                                <div className="grid grid-cols-2 gap-2">
                                                                    <div>
                                                                        <Field
                                                                            label="Device"
                                                                            help={
                                                                                <>
                                                                                    <strong>Device</strong> — where Faster-Whisper runs inference.
                                                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                                        <li><code>cpu</code> — works everywhere; slowest.</li>
                                                                                        <li><code>cuda</code> — NVIDIA GPU; needs CUDA libs in image.</li>
                                                                                        <li><code>auto</code> — pick GPU if available.</li>
                                                                                    </ul>
                                                                                </>
                                                                            }
                                                                        >
                                                                            <Select
                                                                                className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.device ? 'border-yellow-500' : 'border-border'}`}
                                                                                value={fwDevice}
                                                                                onChange={(e) => {
                                                                                    const device = e.target.value;
                                                                                    setPendingSttExtra(prev => {
                                                                                        const currentCompute = prev.compute_type ?? activeModels.stt.compute_type ?? envConfig.FASTER_WHISPER_COMPUTE_TYPE ?? 'int8';
                                                                                        return {
                                                                                            ...prev,
                                                                                            device,
                                                                                            compute_type: device === 'cpu' && currentCompute === 'float16' ? 'int8' : prev.compute_type,
                                                                                        };
                                                                                    });
                                                                                    if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                                                }}
                                                                                disabled={restarting}
                                                                            >
                                                                                <option value="cpu">CPU</option>
                                                                                <option value="auto">Auto</option>
                                                                                <option value="cuda">CUDA</option>
                                                                            </Select>
                                                                        </Field>
                                                                    </div>
                                                                    <div>
                                                                        <Field
                                                                            label="Compute"
                                                                            help={
                                                                                <>
                                                                                    <strong>Compute Type</strong> — numeric precision Faster-Whisper uses for inference.
                                                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                                        <li><code>int8</code> — fastest on CPU, smallest memory.</li>
                                                                                        <li><code>float16</code> — best speed on CUDA; CPU not supported.</li>
                                                                                        <li><code>float32</code> — highest accuracy, slowest.</li>
                                                                                    </ul>
                                                                                </>
                                                                            }
                                                                        >
                                                                            <Select
                                                                                className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.compute_type ? 'border-yellow-500' : 'border-border'}`}
                                                                                value={cpuDevice && fwCompute === 'float16' ? 'int8' : fwCompute}
                                                                                onChange={(e) => {
                                                                                    setPendingSttExtra(prev => ({ ...prev, compute_type: e.target.value }));
                                                                                    if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                                                }}
                                                                                disabled={restarting}
                                                                            >
                                                                                <option value="int8">INT8</option>
                                                                                <option value="float16" disabled={cpuDevice}>Float16 {cpuDevice ? '(CUDA only)' : ''}</option>
                                                                                <option value="float32">Float32</option>
                                                                            </Select>
                                                                        </Field>
                                                                    </div>
                                                                </div>
                                                            );
                                                        })()
                                                    )}
                                                </div>
                                            );
                                        }
                                        if (selectedBackend === 'sherpa') {
                                            return (
                                                <div className="mt-2 space-y-1.5">
                                                    <div>
                                                        <Field
                                                            label="Model Type"
                                                            help={
                                                                <>
                                                                    <strong>Sherpa Model Type</strong> — streaming vs. batched inference mode.
                                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                        <li><code>online</code> — true streaming; lowest latency, partial transcripts.</li>
                                                                        <li><code>offline</code> — VAD-gated batched chunks; better accuracy.</li>
                                                                    </ul>
                                                                </>
                                                            }
                                                        >
                                                            <Select
                                                                className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.sherpa_model_type ? 'border-yellow-500' : 'border-border'}`}
                                                                value={pendingSttExtra.sherpa_model_type ?? (activeModels.stt as any).sherpa_model_type ?? 'online'}
                                                                onChange={(e) => {
                                                                    setPendingSttExtra(prev => ({ ...prev, sherpa_model_type: e.target.value }));
                                                                    if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                                }}
                                                                disabled={restarting}
                                                            >
                                                                <option value="online">Online (Streaming)</option>
                                                                <option value="offline">Offline (VAD-gated)</option>
                                                            </Select>
                                                        </Field>
                                                    </div>
                                                    {((pendingSttExtra.sherpa_model_type ?? (activeModels.stt as any).sherpa_model_type) === 'offline') && (
                                                        <div>
                                                            <Field label="Silero VAD Path" help="Voice activity model the offline Sherpa recogniser uses to split speech. Leave as is unless you installed a different one.">
                                                                <TextInput
                                                                    type="text"
                                                                    className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.sherpa_vad_model_path ? 'border-yellow-500' : 'border-border'}`}
                                                                    value={pendingSttExtra.sherpa_vad_model_path || ''}
                                                                    onChange={(e) => {
                                                                        setPendingSttExtra(prev => ({ ...prev, sherpa_vad_model_path: e.target.value }));
                                                                    }}
                                                                    placeholder="/app/models/vad/silero_vad.onnx"
                                                                    disabled={restarting}
                                                                />
                                                            </Field>
                                                        </div>
                                                    )}
                                                    {(activeModels.stt.sherpa_model_family === 'sense_voice' || isSenseVoicePath(selectedStt)) && (
                                                        <div className="grid grid-cols-2 gap-1.5">
                                                            <div>
                                                                <Field label="SenseVoice Language" htmlFor="models-sensevoice-language" help={<><strong>SenseVoice language hint</strong> — <code>auto</code> detects zh/en/ja/ko/yue per utterance; pin a language to avoid misdetection on short replies.</>}>
                                                                    <Select id="models-sensevoice-language"
                                                                        className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.sherpa_sense_voice_language ? 'border-yellow-500' : 'border-border'}`}
                                                                        value={senseVoiceLanguage}
                                                                        onChange={(e) => {
                                                                            setPendingSttExtra(prev => ({ ...prev, sherpa_sense_voice_language: e.target.value }));
                                                                            if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                                        }}
                                                                        disabled={restarting}
                                                                    >
                                                                        <option value="auto">Auto-detect</option>
                                                                        <option value="zh">Mandarin (zh)</option>
                                                                        <option value="en">English (en)</option>
                                                                        <option value="ja">Japanese (ja)</option>
                                                                        <option value="ko">Korean (ko)</option>
                                                                        <option value="yue">Cantonese (yue)</option>
                                                                    </Select>
                                                                </Field>
                                                            </div>
                                                            <div>
                                                                <Field label="Punctuation (ITN)" htmlFor="models-sensevoice-itn" help={<><strong>Inverse text normalization</strong> — adds punctuation and writes numbers as digits.</>}>
                                                                    <Select id="models-sensevoice-itn"
                                                                        className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.sherpa_sense_voice_use_itn !== undefined ? 'border-yellow-500' : 'border-border'}`}
                                                                        value={String(senseVoiceItn)}
                                                                        onChange={(e) => {
                                                                            setPendingSttExtra(prev => ({ ...prev, sherpa_sense_voice_use_itn: e.target.value === 'true' }));
                                                                            if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                                        }}
                                                                        disabled={restarting}
                                                                    >
                                                                        <option value="true">On</option>
                                                                        <option value="false">Off</option>
                                                                    </Select>
                                                                </Field>
                                                            </div>
                                                        </div>
                                                    )}
                                                </div>
                                            );
                                        }
                                        if (selectedBackend === 'tone') {
                                            return (
                                                <div className="mt-2 space-y-1.5">
                                                    <div>
                                                        <Field
                                                            label="Decoder"
                                                            help={
                                                                <>
                                                                    <strong>T-one Decoder</strong> — decoding strategy.
                                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                        <li><code>beam_search</code> — explores multiple hypotheses with KenLM rescoring; more accurate.</li>
                                                                        <li><code>greedy</code> — takes the top token each step; faster, lower accuracy.</li>
                                                                    </ul>
                                                                </>
                                                            }
                                                        >
                                                            <Select
                                                                className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.tone_decoder_type ? 'border-yellow-500' : 'border-border'}`}
                                                                value={pendingSttExtra.tone_decoder_type ?? (activeModels.stt as any).tone_decoder_type ?? 'beam_search'}
                                                                onChange={(e) => {
                                                                    setPendingSttExtra(prev => ({ ...prev, tone_decoder_type: e.target.value }));
                                                                    if (!pendingChanges.stt) setPendingChanges(prev => ({ ...prev, stt: selectedStt }));
                                                                }}
                                                                disabled={restarting}
                                                            >
                                                                <option value="beam_search">Beam Search</option>
                                                                <option value="greedy">Greedy</option>
                                                            </Select>
                                                        </Field>
                                                    </div>
                                                    {(pendingSttExtra.tone_decoder_type ?? (activeModels.stt as any).tone_decoder_type ?? 'beam_search') === 'beam_search' && (
                                                        <div>
                                                            <Field label="KenLM Path" help="Optional language model that improves T-one beam search accuracy. Leave empty to decode without it.">
                                                                <TextInput
                                                                    type="text"
                                                                    className={`w-full text-xs p-1.5 rounded border bg-background ${pendingSttExtra.tone_kenlm_path ? 'border-yellow-500' : 'border-border'}`}
                                                                    value={pendingSttExtra.tone_kenlm_path || ''}
                                                                    onChange={(e) => {
                                                                        setPendingSttExtra(prev => ({ ...prev, tone_kenlm_path: e.target.value }));
                                                                    }}
                                                                    placeholder="/app/models/stt/t-one/kenlm.bin"
                                                                    disabled={restarting}
                                                                />
                                                            </Field>
                                                        </div>
                                                    )}
                                                </div>
                                            );
                                        }
                                        return null;
                                    })()}
                                    </div>
                                    </div>
                                </section>

                                {/* LLM Model */}
                                <section aria-labelledby="runtime-llm" className="rounded-xl border border-border bg-surface-1 p-5">
                                    <h3 id="runtime-llm" className="mb-3 flex flex-wrap items-center gap-2 font-semibold">LLM{loadBadge('llm')}
                                        {runtimeMode === 'minimal' && <span className="rounded-md bg-brand-muted px-2 py-0.5 text-xs font-medium text-brand-text">Minimal mode</span>}
                                    </h3>
                                    {runtimeMode === 'minimal' && pipelineLLM && (
                                        <div className={`mb-3 rounded border border-border bg-surface-2 px-2 py-1.5 text-xs text-muted-foreground`}>
                                            Saved configuration: <code>{pipelineLLM.provider}</code> LLM of pipeline <code>{pipelineLLM.pipeline}</code>: {pipelineLLMLimits(pipelineLLM)}. Saved configuration; active engine settings are not verified. The built-in LLM is not loaded in minimal mode and is not used, so the settings below have no effect.
                                        </div>
                                    )}
                                    {runtimeMode === 'minimal' && !pipelineLLM && (
                                        <div className="mb-3 flex items-start gap-1.5 text-xs text-amber-500 bg-amber-500/10 rounded px-2 py-1.5">
                                            <AlertTriangle className="w-3.5 h-3.5 mt-0.5 shrink-0" />
                                            <span>Minimal mode — no LLM loaded; tuning changes (context, max tokens, filler) have no effect. Set <code>LOCAL_AI_MODE=full</code> with an LLM model, or add a GPU.</span>
                                        </div>
                                    )}
                                    <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                                    <Field label="Model" help={<>
                                                    <strong>LLM</strong> — large language model loaded by <code>llama-cpp-python</code> in the Local AI Server.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>GGUF format only; quantized weights are fine (Q4_K_M is a good default).</li>
                                                        <li>Larger models = better quality but slower TTFT.</li>
                                                        <li>Chat format is auto-set when switching here.</li>
                                                    </ul>
                                                </>}>
                                    <Select
                                        className="text-xs border-border"
                                        value={pendingChanges.llm || activeModels.llm.path}
                                        onChange={(e) => {
                                            setPendingChanges(prev => ({ ...prev, llm: e.target.value }));
                                        }}
                                        disabled={restarting}
                                    >
                                        {availableModels?.llm?.map((m: any) => (
                                            <option key={m.path} value={m.path}>{m.name}</option>
                                        ))}
                                    </Select>
                                    </Field>

                                    {/* Tuning Controls */}
                                    <div className="flex gap-2">
                                        <div className="flex-1 min-w-0">
                                            <Field
                                                label="Context"
                                                help={
                                                    <>
                                                        <strong>Context</strong> — context-window size (<code>n_ctx</code>) passed to llama.cpp.
                                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                            <li>Larger = more memory of conversation, slower & more RAM.</li>
                                                            <li>Must be {`≤`} the model's trained context length.</li>
                                                            <li>Change requires LLM reload.</li>
                                                        </ul>
                                                    </>
                                                }
                                            >
                                                <Select
                                                    value={pendingLlmConfig.context ?? activeModels.llm.config?.context ?? ''}
                                                    onChange={(e) => {
                                                        const v = e.target.value ? parseInt(e.target.value, 10) : undefined;
                                                        setPendingLlmConfig(prev => ({ ...prev, context: v }));
                                                    }}
                                                    className="px-2 py-1.5 text-xs border-border"
                                                    disabled={restarting}
                                                    title="Change requires LLM reload. Leave blank to keep current value."
                                                >
                                                    <option value="">(unchanged)</option>
                                                    {[768, 1024, 1536, 2048, 3072, 4096].map(v => (
                                                        <option key={v} value={v}>{v}</option>
                                                    ))}
                                                </Select>
                                            </Field>
                                        </div>
                                        <div className="flex-1 min-w-0">
                                            <Field
                                                label="Max Tokens"
                                                help={
                                                    <>
                                                        <strong>Max Tokens</strong> — upper bound on tokens generated per local LLM response.
                                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                            <li>Caps response length and worst-case TTS latency.</li>
                                                            <li>For voice, 80–200 is usually enough.</li>
                                                        </ul>
                                                    </>
                                                }
                                            >
                                                <TextInput
                                                    type="number"
                                                    min={1}
                                                    value={pendingLlmConfig.max_tokens ?? activeModels.llm.config?.max_tokens ?? ''}
                                                    onChange={(e) => {
                                                        const v = e.target.value ? parseInt(e.target.value, 10) : undefined;
                                                        setPendingLlmConfig(prev => ({ ...prev, max_tokens: v }));
                                                    }}
                                                    className="px-2 py-1.5 text-xs border-border"
                                                    disabled={restarting}
                                                    title="Upper bound for each local LLM response."
                                                />
                                            </Field>
                                        </div>
                                    </div>

                                    <div className="grid grid-cols-1 gap-2 text-xs">
                                        <label className="flex items-center justify-between gap-3 rounded-md border border-border bg-background px-2 py-1.5">
                                            <span className="text-muted-foreground flex items-center gap-1">
                                                Filler audio
                                                <HelpTooltip
                                                    content={
                                                        <>
                                                            <strong>Filler audio</strong> — play a short "thinking" sound while the LLM is still generating its first token.
                                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                <li>Hides first-token latency for slower local models.</li>
                                                                <li>Disable if you prefer pure silence before speech.</li>
                                                            </ul>
                                                        </>
                                                    }
                                                />
                                            </span>
                                            <Toggle
                                                role="checkbox"
                                                className="rounded border-border"
                                                checked={pendingRuntimeConfig.enable_filler_audio ?? currentFillerAudio}
                                                onChange={(e) => setPendingRuntimeConfig(prev => ({ ...prev, enable_filler_audio: e.target.checked }))}
                                                disabled={restarting}
                                            />
                                        </label>
                                        <label className="flex items-center justify-between gap-3 rounded-md border border-border bg-background px-2 py-1.5">
                                            <span className="text-muted-foreground flex items-center gap-1">
                                                LLM/TTS overlap
                                                <HelpTooltip
                                                    content={
                                                        <>
                                                            <strong>LLM/TTS overlap</strong> — start synthesizing TTS for each LLM sentence as it streams, instead of waiting for the full response.
                                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                                <li>Dramatically cuts perceived response latency.</li>
                                                                <li>Disable only when debugging streaming glitches.</li>
                                                            </ul>
                                                        </>
                                                    }
                                                />
                                            </span>
                                            <Toggle
                                                role="checkbox"
                                                className="rounded border-border"
                                                checked={pendingRuntimeConfig.llm_streaming_tts_overlap ?? currentStreamingOverlap}
                                                onChange={(e) => setPendingRuntimeConfig(prev => ({ ...prev, llm_streaming_tts_overlap: e.target.checked }))}
                                                disabled={restarting}
                                            />
                                        </label>
                                    </div>
                                    </div>

                                    {/* Runtime Stats */}
                                    {(activeModels.llm.prompt_fit?.system_prompt_tokens != null || activeModels.llm.prompt_fit?.safe_max_tokens != null) && (
                                        <div className="mt-3 rounded-md border border-border bg-muted/20 px-3 py-2">
                                            <div className="grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs md:grid-cols-4">
                                                <div>
                                                    <span className="text-muted-foreground">Prompt tokens</span>
                                                    <span className="ml-1 font-mono font-medium">{activeModels.llm.prompt_fit?.system_prompt_tokens ?? '—'}</span>
                                                </div>
                                                <div>
                                                    <span className="text-muted-foreground">Safe max</span>
                                                    <span className="ml-1 font-mono font-medium">{activeModels.llm.prompt_fit?.safe_max_tokens ?? '—'}</span>
                                                </div>
                                                <div>
                                                    <span className="text-muted-foreground">Tools</span>
                                                    <span className="ml-1 font-mono font-medium">{activeModels.llm.tool_capability?.level || 'unknown'}</span>
                                                </div>
                                                <div>
                                                    <span className="text-muted-foreground">Policy</span>
                                                    <span className="ml-1 font-mono font-medium">{resolveToolPolicy()}</span>
                                                </div>
                                                {activeModels.llm.auto_context?.enabled && (
                                                    <div className="col-span-2 md:col-span-4">
                                                        <span className="text-muted-foreground">Auto ctx</span>
                                                        <span className="ml-1 font-mono font-medium">{activeModels.llm.auto_context?.source || 'auto'}</span>
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    )}
                                </section>

                                {/* TTS Model */}
                                <section aria-labelledby="runtime-tts" className="rounded-xl border border-border bg-surface-1 p-5">
                                    <h3 id="runtime-tts" className="mb-3 flex flex-wrap items-center gap-2 font-semibold">TTS{loadBadge('tts')}</h3>
                                    <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                                    <div className="min-w-0">
                                    <Field label="Model" help={<>
                                                    <strong>TTS</strong> — text-to-speech engine currently loaded by the Local AI Server.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li><code>piper</code> — fast, lightweight, good voice quality.</li>
                                                        <li><code>kokoro</code> — natural prosody; multiple voice files.</li>
                                                        <li><code>melotts</code> — multilingual; requires backend rebuild.</li>
                                                        <li><code>silero</code> — Russian/EU languages; rebuild required.</li>
                                                    </ul>
                                                </>}>
                                    <Select
                                        className="text-xs border-border"
                                        value={pendingChanges.tts || `${activeModels.tts.backend}:${activeModels.tts.path}`}
                                        onChange={(e) => {
                                            const val = e.target.value;
                                            setPendingChanges(prev => ({ ...prev, tts: val }));
                                        }}
                                        disabled={restarting}
                                    >
                                        {availableModels?.tts && Object.entries(availableModels.tts).map(([backend, models]) => (
                                            backend === 'melotts' ? null : (
                                                <optgroup key={backend} label={backend.charAt(0).toUpperCase() + backend.slice(1)}>
                                                    {models.map((m: any) => (
                                                        <option key={m.path} value={`${backend}:${m.path}`}>{m.name}</option>
                                                    ))}
                                                </optgroup>
                                            )
                                        ))}
                                        <optgroup label="MeloTTS">
                                            <option value="melotts:EN-US">
                                                MeloTTS US {!capabilities?.tts?.melotts?.available ? '(requires rebuild)' : ''}
                                            </option>
                                            <option value="melotts:EN-BR">MeloTTS UK</option>
                                            <option value="melotts:EN-AU">MeloTTS AU</option>
                                        </optgroup>
                                    </Select>
                                    </Field>
                                    <div className="mt-2 text-xs text-muted-foreground truncate" title={activeModels.tts.display || activeModels.tts.path}>
                                        {activeModels.tts.display || getModelName(activeModels.tts.path)}
                                    </div>
                                    </div>
                                    </div>
                                </section>
                            </div>
                        </div>
                    )}

                    {serverStatus === 'error' && (
                        <div className="p-4 bg-yellow-500/10 border border-yellow-500/30 rounded-lg">
                            <p className="text-sm text-yellow-800 dark:text-yellow-400 mb-3">
                                Local AI Server is not reachable. The container may still be running.
                            </p>
                            <button
                                onClick={() => {
                                    setStartingServer(true);
                                    axios.post('/api/system/containers/local_ai_server/start')
                                        .then(() => later(() => { fetchActiveModels(); setStartingServer(false); }, 5000))
                                        .catch(() => setStartingServer(false));
                                }}
                                disabled={startingServer}
                                className="w-full flex items-center justify-center gap-2 px-4 py-2 bg-green-600 text-white rounded-md hover:bg-green-700 disabled:opacity-50 transition-colors"
                            >
                                {startingServer ? (
                                    <>
                                        <RefreshCw className="w-4 h-4 animate-spin" />
                                        Starting...
                                    </>
                                ) : (
                                    <>
                                        <Play className="w-4 h-4" />
                                        Start Local AI Server
                                    </>
                                )}
                            </button>
                        </div>
                    )}

                    {/* Apply Changes Button */}
                    {hasPendingApplyChanges && (
                        <div className="mt-4 space-y-3">
                            {restarting && applyProgress && (
                                <div className="p-3 rounded-md border border-blue-500/30 bg-blue-500/10 text-sm space-y-2">
                                    <div className="flex items-center justify-between gap-2">
                                        <div className="font-medium text-blue-700 dark:text-blue-300">
                                            {applyProgress.message}
                                        </div>
                                        <div className="text-xs text-blue-700 dark:text-blue-300">
                                            {applyProgress.percent}%
                                        </div>
                                    </div>
                                    <div className="h-2 rounded-full bg-blue-200/70 dark:bg-blue-900/50 overflow-hidden">
                                        <div
                                            className={`h-full transition-all duration-300 ${applyProgress.phase === 'error' ? 'bg-red-500' : 'bg-blue-500'
                                                }`}
                                            style={{ width: `${applyProgress.percent}%` }}
                                        />
                                    </div>
                                    <div className="flex items-center justify-between text-xs text-blue-800 dark:text-blue-200">
                                        <span>Phase: {applyProgress.phase}</span>
                                        <span>Elapsed: {applyProgress.elapsedSeconds}s</span>
                                    </div>
                                    {applyProgress.details.length > 0 && (
                                        <div className="text-xs text-blue-900 dark:text-blue-100 space-y-0.5 max-h-20 overflow-auto">
                                            {applyProgress.details.map((detail, idx) => (
                                                <div key={`${detail}-${idx}`} className="truncate">• {detail}</div>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            )}
                            {!restarting && compatibilityIssues.length > 0 && (
                                <div className="p-3 rounded-md border border-amber-500/40 bg-amber-500/10 text-sm">
                                    <div className="font-medium text-amber-700 dark:text-amber-300 mb-1">
                                        Compatibility checks found warnings
                                    </div>
                                    <ul className="list-disc pl-5 space-y-1 text-amber-700 dark:text-amber-300">
                                        {compatibilityIssues.map(issue => (
                                            <li key={issue.key}>{issue.message}</li>
                                        ))}
                                    </ul>
                                    {requiresAnyRebuild && (
                                        <div className="mt-2 text-xs text-amber-800 dark:text-amber-200">
                                            Force apply will trigger a full `local_ai_server` image rebuild and recreate.
                                        </div>
                                    )}
                                    <label className="mt-2 flex items-center gap-2 text-xs text-amber-800 dark:text-amber-200">
                                        <Toggle
                                            role="checkbox"
                                            className="rounded border-amber-500/50"
                                            checked={forceIncompatibleApply}
                                            onChange={(e) => setForceIncompatibleApply(e.target.checked)}
                                            disabled={restarting}
                                        />
                                        Force apply incompatible selections
                                        <HelpTooltip content="Apply even though the checks above found problems. A rebuild may run and calls using local models can fail meanwhile." ariaLabel="Force apply help" />
                                    </label>
                                </div>
                            )}
                            <div className="flex gap-2">
                                <button
                                    onClick={applyPendingChanges}
                                    disabled={restarting || (compatibilityIssues.length > 0 && !forceIncompatibleApply)}
                                    className="flex-1 flex items-center justify-center gap-2 px-4 py-2 bg-green-600 text-white rounded-md hover:bg-green-700 disabled:opacity-50 transition-colors"
                                >
                                    {restarting ? (
                                        <>
                                            <RefreshCw className="w-4 h-4 animate-spin" />
                                            Restarting...
                                        </>
                                    ) : (
                                        <>
                                            <CheckCircle2 className="w-4 h-4" />
                                            {requiresAnyRebuild && forceIncompatibleApply ? 'Apply (Force + Rebuild)' : 'Apply Changes & Restart'}
                                        </>
                                    )}
                                </button>
                                <button
                                    onClick={() => {
                                        setPendingChanges({});
                                        setPendingSttExtra({});
                                        setPendingLlmConfig({});
                                        setPendingRuntimeConfig({});
                                        setForceIncompatibleApply(false);
                                    }}
                                    disabled={restarting}
                                    className="px-4 py-2 bg-muted text-muted-foreground rounded-md hover:bg-muted/80 transition-colors"
                                >
                                    Cancel
                                </button>
                            </div>
                        </div>
                    )}
                    </section>
                    <LLMPage scope="local" />
                </div>}

                {pageTab === 'library' && <ModelLibrary
                    catalog={catalog}
                    installed={installedModels}
                    fit={catalogFit}
                    downloads={modelDownloads}
                    activePaths={activePaths}
                    languageNames={languageNames}
                    regionNames={regionNames}
                    loading={loading}
                    downloadingModel={downloadingModel}
                    downloadPercent={downloadProgress && downloadProgress.total_bytes > 0 ? downloadProgress.percent : null}
                    deletingModel={deletingModel}
                    onDownload={(model, type) => void handleDownload(model, type)}
                    onDelete={model => void handleDelete(model)}
                    onEnableBackend={enableBackend}
                    needsBackend={needsBackend}
                />}

                {pageTab === 'community' && <CustomModelsPanel onChanged={fetchModels} />}
            </div>

            <RebuildBackendDialog
                isOpen={rebuildDialog.isOpen}
                backend={rebuildDialog.backend}
                backendDisplayName={rebuildDialog.backendDisplayName}
                estimatedSeconds={rebuildDialog.estimatedSeconds}
                onClose={closeRebuildDialog}
                onComplete={handleRebuildComplete}
            />
        </>
    );
};

export default ModelsPage;
