import { showServiceRecovery, serviceRefusalMessage } from '../utils/serviceRecovery';
import {SetPerAgentNotice, InheritedField, useTextOwnership, omitUnusedText} from '../components/config/SetPerAgentNotice';
import {Field, TextArea} from '../components/ui';
import {useResourceConfig} from '../hooks/useResourceConfig';
import {useSettingsForm, type SaveResult} from '../hooks/useSettingsForm';
import {SaveBar} from '../components/ui/SaveBar';
import {Button, PageHeader, Select, Skeleton} from '../components/ui';
import { providerDefault } from '../config/providerCatalog';
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { usePendingAction } from '../hooks/usePendingAction';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { loadConfigYaml } from '../utils/configCache';
import { Plus, Settings, Trash2, Copy, ArrowRight, Workflow, AlertTriangle, AlertCircle, RefreshCw, Loader2, MoreHorizontal } from 'lucide-react';
import { Modal } from '../components/ui/Modal';
import { IconButton } from '../components/ui/IconButton';
import { YamlErrorBanner } from '../components/ui/YamlErrorBanner';
import { ConfigSection } from '../components/ui/ConfigSection';
import { ConfigCard } from '../components/ui/ConfigCard';
import { Link, useParams, useSearchParams, useNavigate } from 'react-router-dom';
import { SettingsPage } from '../components/shell/SettingsPage';
import HelpTooltip from '../components/ui/HelpTooltip';
import PipelineForm from '../components/config/PipelineForm';
import { ensureModularKey, isFullAgentProvider } from '../utils/providerNaming';
import { normalizeSttOptions } from '../utils/sttAudioContract';
import { useRestartRequired } from '../hooks/useRestartRequired';
import AudioResetButton from '../components/config/AudioResetButton';
import AudioEnvironmentOverrideWarning from '../components/config/AudioEnvironmentOverrideWarning';

function referenceErrorMessage(error: unknown, fallback: string): string {
    const data = (error as {response?: {data?: {detail?: unknown; agents?: unknown}}})?.response?.data;
    if (typeof data?.detail === 'string') {
        const agents = Array.isArray(data.agents) ? data.agents.filter((name): name is string => typeof name === 'string') : [];
        return data.detail + (agents.length ? ': ' + agents.join(', ') : '');
    }
    return error instanceof Error && !axios.isAxiosError?.(error) ? error.message : fallback;
}

const PipelinesPage = () => {
    const [deleteError, setDeleteError] = useState<string | null>(null);
    const { name: routeName } = useParams();
    const navigate = useNavigate();
    const [params] = useSearchParams();
    const section = params.get('tab') || 'general';
    const [agents, setAgents] = useState<any[] | null>(null);
    const [health, setHealth] = useState<Record<string, any>>({});
    useEffect(() => {
        let live = true;
        axios.get('/api/agents').then(response => {if (live && Array.isArray(response.data)) setAgents(response.data);}).catch(() => {});
        axios.get('/api/providers/health').then(response => {if (live) setHealth(response.data.providers || {});}).catch(() => {});
        return () => {live = false;};
    }, []);
    const agentPipeline = (agent: any) => {
        try {return (typeof agent.extra_json === 'string' ? JSON.parse(agent.extra_json) : agent.extra_json)?.pipeline;}
        catch {return undefined;}
    };
    const users = (name: string) => agents?.filter(agent => agentPipeline(agent) === name) || [];
    const status = (key: string) => health[key.toLowerCase()]?.status || 'no_data';
    const worst = (pipeline: any) => ['error','degraded','no_data','healthy'].find(value => ['stt','llm','tts'].some(role => status(pipeline[role] || '') === value)) || 'no_data';
    const { confirm } = useConfirmDialog();
    const { pendingAction, isPending, runAction } = usePendingAction();
    const directory = useResourceConfig('pipelines');
    const ownership = useTextOwnership();
    const report = ownership.error ? undefined : ownership.data;
    const config = directory.query.data?.config ?? {};
    const yamlError = directory.query.data?.yamlError;
    const error = directory.query.error ? 'Could not refresh configuration. Try again.' : null;
    const editorDocument = useRef(config);
    const [editingPipeline, setEditingPipeline] = useState<string | null>(null);
    const editorGeneration = useRef(0);
    const selected = useRef(editingPipeline);
    selected.current = editingPipeline;
    const form = useSettingsForm<any>({
        initial: () => ({}), load: async () => ({}), active: !!editingPipeline, preservesSectionNavigation: true, save: handleSavePipeline,
    });
    const pipelineForm = form.value ?? {};
    const setPipelineForm = form.setValue;
    const activeDocument = useRef(config);
    const active = useSettingsForm<string>({
        initial: () => '', load: async () => '',
        active: !editingPipeline && !!directory.query.data && !yamlError,
        canSave: value => Boolean(activeDocument.current.pipelines?.[value]),
        save: name => writeSettings({...activeDocument.current,active_pipeline:name},activeDocument.current),
    });
    const serverSelection = config.active_pipeline || '';
    useEffect(() => {
        if (!active.dirty && !active.saving && active.value !== serverSelection) active.begin(serverSelection);
    }, [active.dirty,active.saving,active.value,active.begin,serverSelection]);
    async function openEditor(open:()=>void) {
        if (active.saving || isPending()) return;
        if (active.dirty) {
            if (!await confirm({title:'Discard active pipeline change?',description:'Opening this editor discards your unsaved selection.',confirmText:'Discard changes',variant:'destructive'})) return;
            active.begin(serverSelection);
        }
        open();
    }
    const [savedDestination, setSavedDestination] = useState<string | null>(null);
    useEffect(() => {
        if (savedDestination && !form.saving && !form.dirty) {
            setSavedDestination(null);
            setEditingPipeline(null);
            navigate(savedDestination);
        }
    }, [savedDestination, form.saving, form.dirty, navigate]);
    const [lastSave,setLastSave] = useState<SaveResult>();
    async function closeEditor() {
        if (form.saving) return;
        if (form.dirty && !await confirm({title:'Discard changes?',description:'Your unsaved pipeline settings will be discarded.',confirmText:'Discard changes',variant:'destructive'})) return;
        form.begin({});
        setEditingPipeline(null);
        navigate('/pipelines');
    }

    const [isNewPipeline, setIsNewPipeline] = useState(false);
    const { restartRequired, refetch } = useRestartRequired();
    const [restartingEngine, setRestartingEngine] = useState(false);
    const providers = config?.providers || {};

    const compactModelLabel = (val: any) => {
        if (val == null) return '';
        const str = String(val).trim();
        if (!str) return '';
        const looksLikePath =
            str.includes('models/') ||
            str.startsWith('/') ||
            str.endsWith('.onnx') ||
            str.endsWith('.gguf') ||
            str.endsWith('.bin') ||
            str.endsWith('.pt') ||
            str.endsWith('.pth') ||
            str.endsWith('.tflite');
        if (looksLikePath && str.includes('/')) {
            const parts = str.split('/').filter(Boolean);
            return parts[parts.length - 1] || str;
        }
        return str;
    };

    const getProviderModelLabel = (providerKey: string, role: 'stt' | 'llm' | 'tts', pipeline: any) => {
        const provider = (providerKey && providers && (providers as any)[providerKey]) ? (providers as any)[providerKey] : null;
        if (!provider) return 'default';

        if (role === 'stt') {
            const model = provider?.stt_model || provider?.model || pipeline?.options?.stt?.model || '';
            const label = compactModelLabel(model);
            if (label) return label;
            const explicit = pipeline?.options?.stt?.streaming;
            if (explicit != null) return explicit ? 'Streaming' : 'Buffered';
            return providerKey === 'local_stt' ? 'Streaming' : 'Buffered';
        }

        if (role === 'tts') {
            // Local TTS typically stores the voice/model path in `tts_voice`.
            const modelOrVoice = provider?.tts_model || provider?.model_id || provider?.model || provider?.tts_voice || '';
            const label = compactModelLabel(modelOrVoice);
            const voice = provider?.voice || '';
            if (label && voice && voice !== label) return `${label} (${voice})`;
            if (label) return label;
            return pipeline?.options?.tts?.format?.encoding || 'mulaw';
        }

        const llmLabel =
            provider?.chat_model ||
            provider?.llm_model ||
            provider?.model ||
            pipeline?.options?.llm?.chat_model ||
            pipeline?.options?.llm?.model ||
            '';
        return compactModelLabel(llmLabel) || 'default model';
    };


    const handlePipelineAudioResetComplete = async (pipelineName: string,generation:number) => {
        const fresh = await loadConfigYaml(true);
        await directory.query.refetch();
        const refreshed = fresh.yamlError ? undefined : fresh.config;
        await refetch();
        if (refreshed && selected.current === pipelineName && editorGeneration.current===generation) {
            const pipelineData = refreshed.pipelines?.[pipelineName];
            if (pipelineData) {
                const { tools: _legacyTools, ...rest } = pipelineData;
                editorDocument.current = refreshed;
                form.begin({ name: pipelineName, ...rest });
            }
        }
    };

    async function writeSettings(next: any, base: any): Promise<SaveResult> {
        const payload = omitUnusedText(next,report);
        const result = await directory.write(payload, base, {preserveAgentText: payload !== next});
        await refetch();
        setLastSave(result);
        return result;
    }



    const handleReloadAIEngine = async (force: boolean = false) => {
        setRestartingEngine(true);
        try {
            // Pipeline changes may require new providers - use restart to ensure they're loaded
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
                    setRestartingEngine(false);
                    return handleReloadAIEngine(true);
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

    const handleEditPipeline = (name: string) => {
        if (isPending()) return;
        setEditingPipeline(name);
        const existing = config.pipelines?.[name] || {};
        const { tools: _legacyTools, ...rest } = (existing && typeof existing === 'object') ? existing : {};
        editorGeneration.current++;
        editorDocument.current = config;
        form.begin({ name, ...rest });
        setIsNewPipeline(false);
        navigate('/pipelines/' + encodeURIComponent(name));
    };

    useEffect(() => {
        if (routeName && config.pipelines?.[routeName] && !editingPipeline) handleEditPipeline(routeName);
    }, [routeName, directory.query.data]);

    const handleAddPipeline = () => {
        if (isPending()) return;
        editorGeneration.current++;
        editorDocument.current = config;
        setEditingPipeline('new_pipeline');
        form.begin({
            name: '',
            stt: 'local_stt',
            llm: 'openai_llm',
            tts: 'local_tts',
            options: {
                stt: { streaming: true, chunk_ms: 160, stream_format: 'pcm16_16k' },
                llm: { model: providerDefault('openai', 'chat_model'), reasoning_effort: 'none', max_tokens: 150 },
                tts: { format: { encoding: 'mulaw', sample_rate: 8000 } }
            }
        });
        setIsNewPipeline(true);
    };

    const handleClonePipeline = (name: string) => {
        if (isPending()) return;
        const sourceData = config.pipelines?.[name] || {};
        let cloneName = `${name}_copy`;
        let suffix = 2;
        while (config.pipelines?.[cloneName]) {
            cloneName = `${name}_copy_${suffix}`;
            suffix++;
        }
        editorGeneration.current++;
        editorDocument.current = config;
        setEditingPipeline('new_pipeline');
        const { tools: _legacyTools, ...rest } = (sourceData && typeof sourceData === 'object') ? sourceData : {};
        form.begin({ ...rest, name: cloneName });
        setIsNewPipeline(true);
    };

    const handleDeletePipeline = (name: string) => runAction(`delete:${name}`, async () => {
        // P0 Guard: Check if this is the active pipeline
        if (config.active_pipeline === name) {
            toast.error(`Cannot delete pipeline "${name}"`, { description: 'Please set a different active pipeline first.' });
            return;
        }

        // P1 Guard: Check if any contexts reference this pipeline
        if (!agents || users(name).length) {
            toast.error('Cannot delete pipeline', {description: agents ? 'An agent uses this pipeline.' : 'Agent usage is unavailable.'});
            return;
        }
        try {
            const response = await axios.get('/api/agents');
            if (!Array.isArray(response.data) || response.data.some((agent: any) => agentPipeline(agent) === name)) {
                toast.error('Cannot delete pipeline', {description:'An agent uses this pipeline or usage is unavailable.'});
                return;
            }
            setAgents(response.data);
        } catch {
            toast.error('Cannot delete pipeline', {description:'Agent usage is unavailable.'});
            return;
        }
        const contexts = config.contexts || {};
        const usingContexts = Object.entries(contexts)
            .filter(([_, ctx]) => (ctx as any).pipeline === name)
            .map(([ctxName]) => ctxName);

        if (usingContexts.length) {
            toast.error('Cannot delete pipeline', {description:'A legacy agent context uses this pipeline.'});
            return;
        }
        const confirmMessage = `Are you sure you want to delete pipeline "${name}"?`;

        const confirmed = await confirm({
            title: 'Delete Pipeline?',
            description: confirmMessage,
            confirmText: 'Delete',
            variant: 'destructive'
        });
        if (!confirmed) return;
        const newPipelines = { ...config.pipelines };
        delete newPipelines[name];
        try {
            await writeSettings({ ...config, pipelines: newPipelines }, config);
        } catch (error) {
            setDeleteError(referenceErrorMessage(error, 'Failed to delete pipeline.'));
        }
    });

    async function handleSavePipeline(): Promise<SaveResult> {
        if (!pipelineForm.name) {
            toast.error('Pipeline name is required');
            throw new Error('Pipeline name is required');
        }

        const pipelineName = isNewPipeline ? pipelineForm.name : editingPipeline;
        if (!pipelineName) throw new Error('Choose a pipeline.');

        const normalizedForm = {
            ...pipelineForm,
            stt: ensureModularKey(pipelineForm.stt || '', 'stt'),
            llm: ensureModularKey(pipelineForm.llm || '', 'llm'),
            tts: ensureModularKey(pipelineForm.tts || '', 'tts'),
        };

        // Tools allowlists belong to Contexts. Strip pipeline-level tools from the saved config.
        if ('tools' in normalizedForm) {
            delete normalizedForm.tools;
        }

        // Validate required components
        if (!normalizedForm.stt || !normalizedForm.llm || !normalizedForm.tts) {
            toast.error('STT, LLM, and TTS providers are required');
            throw new Error('STT, LLM, and TTS providers are required');
        }

        // Validate provider existence
        const providers = config.providers || {};
        if (!providers[normalizedForm.stt]) {
            toast.error(`STT provider '${normalizedForm.stt}' does not exist`);
            throw new Error(`STT provider '${normalizedForm.stt}' does not exist`);
        }
        if (!providers[normalizedForm.llm]) {
            toast.error(`LLM provider '${normalizedForm.llm}' does not exist`);
            throw new Error(`LLM provider '${normalizedForm.llm}' does not exist`);
        }
        if (!providers[normalizedForm.tts]) {
            toast.error(`TTS provider '${normalizedForm.tts}' does not exist`);
            throw new Error(`TTS provider '${normalizedForm.tts}' does not exist`);
        }

        // Block full agents in modular slots
        if (isFullAgentProvider(providers[normalizedForm.stt], normalizedForm.stt) || isFullAgentProvider(providers[normalizedForm.llm], normalizedForm.llm) || isFullAgentProvider(providers[normalizedForm.tts], normalizedForm.tts)) {
            toast.error('Full-agent providers cannot be used in modular pipeline slots. Please select modular providers with a single capability.');
            throw new Error('Full-agent providers cannot be used in modular pipeline slots. Please select modular providers with a single capability.');
        }

        // Basic compatibility check: ensure provider capabilities match roles
        const sttCaps = providers[normalizedForm.stt]?.capabilities || [];
        const llmCaps = providers[normalizedForm.llm]?.capabilities || [];
        const ttsCaps = providers[normalizedForm.tts]?.capabilities || [];
        if (sttCaps.length && !sttCaps.includes('stt')) {
            toast.error(`Provider '${normalizedForm.stt}' is not marked as STT-capable.`);
            throw new Error(`Provider '${normalizedForm.stt}' is not marked as STT-capable.`);
        }
        if (llmCaps.length && !llmCaps.includes('llm')) {
            toast.error(`Provider '${normalizedForm.llm}' is not marked as LLM-capable.`);
            throw new Error(`Provider '${normalizedForm.llm}' is not marked as LLM-capable.`);
        }
        if (ttsCaps.length && !ttsCaps.includes('tts')) {
            toast.error(`Provider '${normalizedForm.tts}' is not marked as TTS-capable.`);
            throw new Error(`Provider '${normalizedForm.tts}' is not marked as TTS-capable.`);
        }

        // Check for disabled providers
        const components = ['stt', 'llm', 'tts'];
        const disabledComponents: string[] = [];

        components.forEach(comp => {
            const providerName = normalizedForm[comp];
            if (providerName && providers[providerName] && providers[providerName].enabled === false) {
                disabledComponents.push(`${comp.toUpperCase()}: ${providerName}`);
            }
        });

        if (disabledComponents.length > 0) {
            toast.error('Cannot save pipeline - disabled providers', { description: `The following are disabled: ${disabledComponents.join(', ')}` });
            throw new Error('Cannot save pipeline - disabled providers');
        }

        const newConfig = { ...config, pipelines: { ...config.pipelines } };
        if (!newConfig.pipelines) newConfig.pipelines = {};

        const { name, ...pipelineData } = normalizedForm;

        // Merge with existing config
        const existingData = !isNewPipeline && config.pipelines ? config.pipelines[pipelineName] : {};
        const mergedPipeline = { ...existingData, ...pipelineData };
        // Tools are configured per-context only (pipelines.*.tools is deprecated).
        delete (mergedPipeline as any).tools;

        // If the user swaps a component provider, provider-specific option keys from the old provider can linger
        // (e.g., Groq TTS voice "hannah" carried into OpenAI TTS and causing silent greetings).
        // Keep only portable TTS options when TTS provider changes.
        if (!isNewPipeline && existingData?.tts && mergedPipeline.tts && existingData.tts !== mergedPipeline.tts) {
            const existingTtsOpts = (existingData.options || {}).tts || {};
            const nextTtsOpts = (mergedPipeline.options || {}).tts || existingTtsOpts;
            const portable: any = {};
            if (nextTtsOpts && typeof nextTtsOpts === 'object') {
                if (nextTtsOpts.format) portable.format = nextTtsOpts.format;
                if (nextTtsOpts.response_format) portable.response_format = nextTtsOpts.response_format;
                if (nextTtsOpts.chunk_size_ms != null) portable.chunk_size_ms = nextTtsOpts.chunk_size_ms;
                if (nextTtsOpts.timeout_sec != null) portable.timeout_sec = nextTtsOpts.timeout_sec;
                if (nextTtsOpts.response_timeout_sec != null) portable.response_timeout_sec = nextTtsOpts.response_timeout_sec;
                if (nextTtsOpts.mode) portable.mode = nextTtsOpts.mode;
                if (nextTtsOpts.output_resampler) portable.output_resampler = nextTtsOpts.output_resampler;
                if (typeof nextTtsOpts.streaming_overlap === 'boolean') portable.streaming_overlap = nextTtsOpts.streaming_overlap;
            }
            mergedPipeline.options = { ...(mergedPipeline.options || {}), tts: portable };
        }

        // Keep only portable STT options when STT provider changes (avoid carrying provider-specific models).
        if (!isNewPipeline && existingData?.stt && mergedPipeline.stt && existingData.stt !== mergedPipeline.stt) {
            const existingSttOpts = (existingData.options || {}).stt || {};
            const nextSttOpts = (mergedPipeline.options || {}).stt || existingSttOpts;
            mergedPipeline.options = {
                ...(mergedPipeline.options || {}),
                stt: normalizeSttOptions(mergedPipeline.stt, nextSttOpts, providers, {
                    preserveStreamingChoice: false,
                }),
            };
        }

        // Keep only portable LLM options when LLM provider changes (avoid carrying provider-specific base_url/model).
        if (!isNewPipeline && existingData?.llm && mergedPipeline.llm && existingData.llm !== mergedPipeline.llm) {
            const existingLlmOpts = (existingData.options || {}).llm || {};
            const nextLlmOpts = (mergedPipeline.options || {}).llm || existingLlmOpts;
            const portable: any = {};
            if (nextLlmOpts && typeof nextLlmOpts === 'object') {
                if (nextLlmOpts.max_tokens != null) portable.max_tokens = nextLlmOpts.max_tokens;
                if (nextLlmOpts.temperature != null) portable.temperature = nextLlmOpts.temperature;
                if (nextLlmOpts.top_p != null) portable.top_p = nextLlmOpts.top_p;
                if (nextLlmOpts.top_k != null) portable.top_k = nextLlmOpts.top_k;
                if (nextLlmOpts.response_timeout_sec != null) portable.response_timeout_sec = nextLlmOpts.response_timeout_sec;
                if (nextLlmOpts.timeout_sec != null) portable.timeout_sec = nextLlmOpts.timeout_sec;
                if (nextLlmOpts.mode) portable.mode = nextLlmOpts.mode;
            }
            mergedPipeline.options = { ...(mergedPipeline.options || {}), llm: portable };
        }

        // Always normalize STT options for the selected STT provider. This prevents stale cloud STT keys
        // (e.g., response_format/temperature/chunk_ms=4000) from breaking local_stt when users swap providers.
        mergedPipeline.options = { ...(mergedPipeline.options || {}) };
        mergedPipeline.options.stt = normalizeSttOptions(
            mergedPipeline.stt,
            (mergedPipeline.options || {}).stt,
            providers,
        );

        newConfig.pipelines[pipelineName] = mergedPipeline;

        try {
            const result = await writeSettings(newConfig,editorDocument.current);
            setSavedDestination('/pipelines');
            return result;
        } catch (err) {
            const message = referenceErrorMessage(err, 'Failed to save configuration');
            toast.error('Failed to save configuration');
            throw new Error(message);
        }
    }

    const generation = editorGeneration.current;
    if (directory.query.loading) return <Skeleton label="Loading configuration…"/>;
    if (!directory.query.data) return <div role="alert" className="p-6">Could not load configuration. <button onClick={()=>void directory.query.refetch()}>Retry</button></div>;
    if (yamlError) {
        return (
            <div className="space-y-4 p-6">
            <YamlErrorBanner error={yamlError} />
                <div className="flex items-center justify-between rounded-md border border-red-500/30 bg-red-500/10 p-4 text-red-700 dark:text-red-400">
                    <div className="flex items-center">
                        <AlertTriangle className="mr-2 h-5 w-5" />
                        Pipeline editing is disabled while `config/ai-agent.yaml` has YAML errors. Fix the YAML and reload.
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

    return (
        <fieldset disabled={!!pendingAction || form.saving || active.saving} aria-busy={!!pendingAction || form.saving || active.saving} className="min-w-0 space-y-6">
                <Modal isOpen={deleteError !== null} onClose={() => setDeleteError(null)} title="Cannot delete pipeline"
                footer={<Button onClick={() => setDeleteError(null)}>Close</Button>}>
                <p role="alert">{deleteError}</p>
            </Modal>
            {restartRequired && (
                <div className="bg-orange-500/15 border-orange-500/30 border text-yellow-800 dark:text-yellow-500 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        Changes to pipeline configurations require an AI Engine restart to take effect.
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

            <AudioEnvironmentOverrideWarning />

            {!editingPipeline && <><PageHeader title="Pipelines" description={<>{Object.keys(config.pipelines || {}).length} pipelines · {Object.keys(config.pipelines || {}).filter(name => users(name).length).length} used by agents · Default: {config.active_pipeline || 'None'} · {Object.values(config.pipelines || {}).reduce<number>((count, pipeline: any) => count + ['stt','llm','tts'].filter(role => ['error','degraded'].includes(status(pipeline[role] || ''))).length, 0)} component failing</>}
                actions={<div className="flex flex-wrap items-center gap-2">
                    {!editingPipeline && <SaveBar dirty={active.dirty} saving={active.saving} error={active.error} applyHint="Applies to new calls" lastResult={active.lastResult ?? lastSave}
                        onSave={()=>void active.save()} onReset={()=>active.begin(serverSelection)}/>}
                    <button
                    onClick={()=>void openEditor(handleAddPipeline)}
                    className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
                >
                    <Plus className="w-4 h-4 mr-2" />
                    Add Pipeline
                </button></div>}/>

            <ConfigSection title="Default pipeline" description="Used by agents that do not pick their own pipeline or full agent (set per agent in Agents → AI engine).">
                <HelpTooltip content="Agents that do not choose their own engine use this pipeline."/>
                <ConfigCard>
                    <div className="flex items-center space-x-4">
                        <Select
                            className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background file:border-0 file:bg-transparent file:text-sm file:font-medium placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
                            aria-label="Default pipeline"
                            value={active.value || ''}
                            onChange={e => {
                                if (!active.dirty) activeDocument.current = config;
                                active.setValue(e.target.value);
                            }}
                        >
                            <option value="" disabled>Select a pipeline...</option>
                            {Object.keys(config.pipelines || {}).map((name) => (
                                <option key={name} value={name}>{name}</option>
                            ))}
                        </Select>

                    </div>
                </ConfigCard>
            </ConfigSection>

            <ConfigSection title="Pipelines" description="Configure how audio streams are processed.">
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                    {Object.entries(config.pipelines || {}).map(([name, pipeline]: [string, any]) => (
                        <ConfigCard key={name} className="group relative hover:border-primary/50 transition-colors">
                            <div className="flex justify-between items-start mb-4">
                                <div className="flex items-center gap-3">
                                    <div className="p-2 bg-secondary rounded-md">
                                        <Workflow className="w-5 h-5 text-primary" />
                                    </div>
                                    <h4 className="font-semibold text-lg">{name}</h4>
                                    {config.active_pipeline === name && (
                                        <span className="ml-2 px-2 py-0.5 rounded-full text-xs font-medium bg-green-500/10 text-green-500 flex items-center gap-1">
                                            <div className="w-1.5 h-1.5 rounded-full bg-green-500 animate-pulse"></div>
                                            Default
                                        </span>
                                    )}
                                </div>
                                <div className="flex items-center gap-1">
                                    <Button
                                        variant="ghost"
                                        aria-label={`Edit pipeline ${name}`}
                                        title={`Edit pipeline ${name}`}
                                        onClick={() => void openEditor(()=>handleEditPipeline(name))}
                                        className="gap-2 p-2 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground"
                                    ><Settings aria-hidden="true" className="w-4 h-4"/>Edit</Button>
                                    <details className="relative"><summary aria-label={`More actions for pipeline ${name}`} className="cursor-pointer list-none rounded p-2 hover:bg-accent"><MoreHorizontal size={18}/></summary><div className="absolute right-0 z-10 flex min-w-40 items-center gap-1 rounded border bg-card p-2 shadow-md">
                                    <IconButton
                                        icon={Copy}
                                        onClick={() => void openEditor(()=>handleClonePipeline(name))}
                                        className="p-2 hover:bg-accent rounded-md text-muted-foreground hover:text-foreground"
                                        label={`Clone pipeline ${name}`}
                                        title="Clone pipeline"
                                    />
                                            <IconButton
                                        icon={pendingAction === `delete:${name}` ? Loader2 : Trash2}
                                        iconClassName={pendingAction === `delete:${name}` ? 'animate-spin' : undefined}
                                        aria-busy={pendingAction === `delete:${name}`}
                                        variant="destructive"
                                        label={`Delete pipeline ${name}`}
                                        disabled={!agents || users(name).length > 0 || config.active_pipeline === name || Object.values(config.contexts || {}).some((context: any) => context.pipeline === name)}
                                        title={!agents ? 'Agent usage is unavailable' : users(name).length ? 'An agent uses this pipeline' : 'Delete pipeline'}
                                        onClick={() => handleDeletePipeline(name)}
                                        className="p-2 hover:bg-destructive/10 rounded-md text-destructive"
                                    />
                                    <Button variant="secondary" disabled={active.value === name} onClick={() => {if (!active.dirty) activeDocument.current = config; active.setValue(name);}}>Set as default</Button>
                                    </div></details>
                                </div>
                            </div>

                            <div className="mb-3 flex items-center gap-2 text-sm"><span>{worst(pipeline).replace('_',' ')}</span><HelpTooltip content="Worst state of the three providers this pipeline uses."/></div>
                            <div className="flex items-center space-x-2 text-sm overflow-x-auto pb-2 scrollbar-thin scrollbar-thumb-secondary">
                                {/* STT Node */}
                                <div className="flex flex-col items-center p-3 bg-secondary/50 rounded-lg min-w-[120px] border border-border">
                                    <span className="font-semibold text-xs uppercase tracking-wider text-muted-foreground mb-1">STT</span>
                                    <span className="font-medium">{pipeline.stt || 'default'}</span><span className="inline-flex items-center gap-1 text-xs">● {status(pipeline.stt || '').replace('_',' ')}<HelpTooltip content="Health of this step's provider from recent calls."/></span>
                                    <span className="text-xs text-muted-foreground mt-1">
                                        {getProviderModelLabel(pipeline.stt || '', 'stt', pipeline)}
                                    </span>
                                </div>

                                <ArrowRight className="w-4 h-4 text-muted-foreground flex-shrink-0" />

                                {/* LLM Node */}
                                <div className="flex flex-col items-center p-3 bg-accent/50 rounded-lg min-w-[120px] border border-accent-foreground/10">
                                    <span className="font-semibold text-xs uppercase tracking-wider text-primary mb-1">LLM</span>
                                    <span className="font-medium">{pipeline.llm || 'default'}</span><span className="inline-flex items-center gap-1 text-xs">● {status(pipeline.llm || '').replace('_',' ')}<HelpTooltip content="Health of this step's provider from recent calls."/></span>
                                    <span className="text-xs text-muted-foreground mt-1">
                                        {getProviderModelLabel(pipeline.llm || '', 'llm', pipeline)}
                                    </span>
                                </div>

                                <ArrowRight className="w-4 h-4 text-muted-foreground flex-shrink-0" />

                                {/* TTS Node */}
                                <div className="flex flex-col items-center p-3 bg-secondary/50 rounded-lg min-w-[120px] border border-border">
                                    <span className="font-semibold text-xs uppercase tracking-wider text-muted-foreground mb-1">TTS</span>
                                    <span className="font-medium">{pipeline.tts || 'default'}</span><span className="inline-flex items-center gap-1 text-xs">● {status(pipeline.tts || '').replace('_',' ')}<HelpTooltip content="Health of this step's provider from recent calls."/></span>
                                    <span className="text-xs text-muted-foreground mt-1">
                                        {getProviderModelLabel(pipeline.tts || '', 'tts', pipeline)}
                                    </span>
                                </div>
                            </div>

                            <div className="mt-3 flex flex-wrap items-center gap-2 text-sm"><span>Used by</span><HelpTooltip content="Agents that use this pipeline. Delete is blocked while any agent does."/>{!agents ? <span>Usage unavailable</span> : users(name).length ? users(name).map(agent => <Link key={agent.slug} className="rounded border px-2 py-1" to={'/agents/'+encodeURIComponent(agent.slug)+'/edit'}>{agent.display_name || agent.slug}</Link>) : <span>Not used by any agent</span>}</div>
                            {['stt','llm','tts'].filter(role => ['error','degraded'].includes(status(pipeline[role] || ''))).map(role => <p key={role} className="mt-2 text-sm"><Link to={'/providers/'+encodeURIComponent(pipeline[role])}>Open {pipeline[role]} in Providers →</Link> <HelpTooltip content="This step's provider has a problem. Fix it on the provider's page."/></p>)}
                            {name === 'local_only'  && (
                                <div className="mt-3 p-2 bg-yellow-500/10 border border-yellow-500/20 rounded text-xs text-yellow-800 dark:text-yellow-400 flex items-start gap-2">
                                    <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                                    <div>
                                        <strong>Hardware Warning:</strong> This pipeline runs entirely on your local machine.
                                        Ensure you have sufficient RAM (8GB+) and CPU/GPU resources.
                                    </div>
                                </div>
                            )}
                        </ConfigCard>
                    ))}
                    {Object.keys(config.pipelines || {}).length === 0 && (
                        <div className="col-span-full p-8 border border-dashed rounded-lg text-center text-muted-foreground">
                            No pipelines configured. Click "Add Pipeline" to create one.
                        </div>
                    )}
                </div>
            </ConfigSection ></>}

            {editingPipeline && <div data-testid="pipeline-settings" onClickCapture={event => {
                const link = (event.target as HTMLElement).closest('a');
                if (link?.getAttribute('href') === '/pipelines') {event.preventDefault(); event.stopPropagation(); void closeEditor();}
            }}><SettingsPage
                back={{to:'/pipelines',label:'Back to pipelines'}} eyebrow="Pipeline settings" name={isNewPipeline ? 'Add Pipeline' : editingPipeline}
                onSave={()=>void form.save()} tabs={[{id:'general',label:'General'},{id:'language-model',label:'Language model'},{id:'speech-playback',label:'Speech & playback'}]}
                savedResult={isNewPipeline ? form.lastResult : undefined}
                saving={form.saving}
                actions={<div className="flex flex-wrap items-center gap-2">{isNewPipeline ? <><Button loading={form.saving} onClick={()=>void form.save()}>Create pipeline</Button>{form.error instanceof Error && <p role="alert">{form.error.message}</p>}</> : <SaveBar dirty={form.dirty} saving={form.saving} lastResult={form.lastResult} error={form.error} applyHint="Applies to new calls" onReset={()=>form.reset()} onSave={()=>void form.save()}/>}</div>}
                secondaryActions={<Button variant="secondary" onClick={()=>void closeEditor()}>Cancel</Button>}
            >
                <SetPerAgentNotice prefix={'pipelines.'+editingPipeline+'.options.llm'} existing={!isNewPipeline} report={report}>
                <PipelineForm
                    config={pipelineForm}
                    providers={config.providers}
                    onChange={setPipelineForm}
                    isNew={isNewPipeline}
                    section={section}
                />
                    {(pipelineForm?.options?.llm?.system_prompt !== undefined || report?.usage['pipelines.'+editingPipeline+'.options.llm.system_prompt']?.length) ? (
                        <InheritedField name="system_prompt"><Field label="System Prompt" help="Legacy fallback instruction inherited by agents that do not own their prompt."><TextArea
                            value={pipelineForm.options?.llm?.system_prompt ?? ''}
                            onChange={event=>setPipelineForm({...pipelineForm, options:{...pipelineForm.options,
                                llm:{...pipelineForm.options?.llm,system_prompt:event.target.value}}})}
                        /></Field></InheritedField>
                    ) : null}
                </SetPerAgentNotice>
                {section === 'speech-playback' && !isNewPipeline && <AudioResetButton scope="pipeline" target={editingPipeline} onResetComplete={()=>handlePipelineAudioResetComplete(editingPipeline,generation)}/>}
            </SettingsPage></div>}
        </fieldset>
    );
};

export default PipelinesPage;
