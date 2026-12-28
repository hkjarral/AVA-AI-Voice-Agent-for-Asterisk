import {useSearchParams} from 'react-router-dom';
import MCPPage from './MCPPage';
import {ToolDirectoryTabs,ToolDirectoryCounts} from '../components/config/ToolDirectoryNavigation';
import { showServiceRecovery, serviceRefusalMessage } from '../utils/serviceRecovery';
import { useState, useEffect, useMemo, useRef, useLayoutEffect } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import yaml from 'js-yaml';
import { ArrowLeft, AlertCircle, RefreshCw, Loader2, Search, ChevronDown, ChevronRight } from 'lucide-react';
import { YamlErrorBanner } from '../components/ui/YamlErrorBanner';
import { ConfigCard } from '../components/ui/ConfigCard';
import { CallerVerificationPanel } from '../components/config/CallerVerificationPanel';
import { ToolList } from '../components/config/ToolList';
import { ToolSection, toolSections, toolDefaults } from '../components/config/toolSections';
import ToolForm from '../components/config/ToolForm';
import HTTPToolForm from '../components/config/HTTPToolForm';
import { useAuth } from '../auth/AuthContext';
import { sanitizeConfigForSave } from '../utils/configSanitizers';
import { type ConfigYaml, getCachedConfig, loadConfigYaml } from '../utils/configCache';
import { useAsyncScope } from '../hooks/useAsyncScope';
import { useRestartRequired } from '../hooks/useRestartRequired';

const TOOL_CONFIG_QUERIES = ['tools', 'agents', 'pipelines', 'changes', 'home'];
const UNKNOWN_APPLY_STATUS = 'Saved. Apply status is unknown. Refresh status before retrying.';
const UNKNOWN_SAVE_STATUS = 'Save outcome is unknown. Check saved configuration before retrying.';

import { useQuery, useQueryStore } from '../lib/query';
import { equalSettings, useSettingsForm } from '../hooks/useSettingsForm';
import { settingsSaveResult } from '../hooks/settingsSaveResult';
import { SaveBar } from '../components/ui/SaveBar';
import { Button, PageHeader, Skeleton, StatusBadge, TextInput } from '../components/ui';

type ToolPhase = 'in_call' | 'pre_call' | 'post_call' | 'catalog';

type ToolParam = {
    name: string;
    type: string;
    description: string;
    required?: boolean;
};

type ToolDef = {
    name: string;
    description: string;
    category?: string;
    phase?: string;
    is_global?: boolean;
    source?: 'builtin' | 'http' | 'mcp' | 'unknown' | string;
    parameters?: ToolParam[];
};

const ToolsPage = () => {
    const [params]=useSearchParams();
    return params.get('tab')==='mcp'?<MCPPage embedded/>:<ToolsConfiguration/>;
};
const ToolsConfiguration = () => {
    const [params]=useSearchParams();
    const tab=params.get('tab');
    const activePhase:ToolPhase=tab==='pre-call'?'pre_call':tab==='post-call'?'post_call':tab==='catalog'?'catalog':'in_call';
    const [addRequests,setAddRequests]=useState({pre_call:0,in_call:0,post_call:0});
    const addCustom=()=>{const phase=activePhase==='catalog'?'in_call':activePhase;setAddRequests(previous=>({...previous,[phase]:previous[phase]+1}));};
    const { confirm } = useConfirmDialog();
    const { token } = useAuth();
    const { isMounted, beginRead, cancelRead } = useAsyncScope();
    const currentToken = useRef(token);
    useLayoutEffect(() => {
        currentToken.current = token;
        // A changed token invalidates reads, not accepted server-side writes.
        setCheckingApplyStatus(false);
        return () => cancelRead('tool-apply-status');
    }, [token, cancelRead]);
    const cache = useQueryStore();
    const configRead = useQuery<ConfigYaml>('tools/config', () => loadConfigYaml(true), {
        staleMs: 15000,
    });
    const catalog = useQuery<ToolDef[]>(
        'tools/catalog',
        async () => {
            const res = await axios.get('/api/tools/catalog');
            return Array.isArray(res.data?.tools) ? res.data.tools : [];
        },
        { staleMs: 15000 }
    );
    const cachedAtMount = useMemo(() => getCachedConfig(), []);
    const [refreshConflict, setRefreshConflict] = useState(false);
    const [bufferedInput, setBufferedInput] = useState(false);
    const [editorVersion, setEditorVersion] = useState(0);

    const [selectedSection, setSelectedSection] = useState<ToolSection | null>(() => {
        const requested = new URLSearchParams(window.location.search).get('section');
        return toolSections.some(tool => tool.key === requested) ? requested as ToolSection : null;
    });
    const [query, setQuery] = useState('');
    const [httpEditing, setHttpEditing] = useState(false);
    const headingRef = useRef<HTMLDivElement>(null);
    const selectionTriggerRef = useRef<HTMLElement | null>(null);
    const selectedTool = selectedSection === 'defaults' ? toolDefaults : toolSections.find(tool => tool.key === selectedSection);
    const selectSection = (section: ToolSection) => {
        selectionTriggerRef.current = document.activeElement as HTMLElement;
        setSelectedSection(section);
    };
    useEffect(() => {
        if (selectedSection) {
            const heading = headingRef.current?.querySelector('h1');
            if (heading) {
                heading.tabIndex = -1;
                heading.focus();
            }
        } else selectionTriggerRef.current?.focus();
    }, [selectedSection]);
    const loading = !configRead.data && !cachedAtMount && !configRead.error;
    const loadError = configRead.error && !configRead.data && !cachedAtMount;
    const yamlError = (configRead.data ?? cachedAtMount)?.yamlError;
    const [saving, setSaving] = useState(false);

    const [applyStatus, setApplyStatus] = useState<string | null>(null);
    const [applyUncertain, setApplyUncertain] = useState(false);
    const [checkingApplyStatus, setCheckingApplyStatus] = useState(false);
    const { restartRequired, applyRequired, recommendedApplyMethod, stateStale, refetch, refreshAndRead } = useRestartRequired();
    const [restartingEngine, setRestartingEngine] = useState(false);
    const toolCatalog = catalog.data ?? [];
    const toolCatalogError = catalog.error ? 'Could not refresh the tool catalog.' : null;
    const toolCatalogLoading = catalog.loading;
    const fetchToolCatalog = catalog.refetch;
    const [toolCatalogQuery, setToolCatalogQuery] = useState('');
    const [toolCatalogExpanded, setToolCatalogExpanded] = useState<Record<string, boolean>>({});

    const acceptedDraft = useRef<any>(undefined);
    const settingsForm = useSettingsForm<any>({
        initial: () => configRead.data?.config ?? cachedAtMount?.config ?? {},
        load: async () => (await loadConfigYaml(true)).config,
        save: handleSave,
        acceptedValue: submitted => acceptedDraft.current ?? submitted,
        uncommitted: bufferedInput || saving,
        canSave: () =>
            activePhase !== 'catalog' &&
            !refreshConflict &&
            !yamlError &&
            !saving &&
            !restartingEngine &&
            !applyUncertain &&
            !checkingApplyStatus &&
            !configRead.error,
        preparing: httpEditing,
        invalidate: TOOL_CONFIG_QUERIES,
    });
    const config = settingsForm.value ?? {};
    const dirty = settingsForm.dirty;
    const configRef = useRef(config);
    configRef.current = config;
    const setConfig = (update: any) => {
        const next = typeof update === 'function' ? update(configRef.current) : update;
        configRef.current = next;
        setBufferedInput(false);
        settingsForm.setValue(next);
    };
    const expectedRevision = useRef<string | null | undefined>(undefined);
    const lastRead = useRef(configRead.data);
    useEffect(() => {
        const incoming = configRead.data;
        if (saving || settingsForm.saving || !incoming || incoming === lastRead.current) return;
        const previous = lastRead.current;
        lastRead.current = incoming;
        if (dirty || httpEditing || bufferedInput) {
            if (
                (!previous || !equalSettings(incoming.config, previous.config)) &&
                !equalSettings(incoming.config, settingsForm.savedValue)
            )
                setRefreshConflict(true);
            return;
        }
        if (previous && equalSettings(incoming.config, previous.config)) return;
        if (equalSettings(incoming.config, settingsForm.savedValue)) return;
        if (!equalSettings(incoming.config?.caller_verification, settingsForm.savedValue?.caller_verification))
            expectedRevision.current = undefined;
        configRef.current = incoming.config;
        settingsForm.begin(incoming.config);
    }, [
        configRead.data,
        dirty,
        httpEditing,
        bufferedInput,
        saving,
        settingsForm.saving,
        settingsForm.savedValue,
        settingsForm.begin,
    ]);

    const hangupUsage = useMemo(() => {
        const providers = (config && typeof config === 'object') ? (config as any).providers : null;
        const googleLiveMarkersEnabledRaw = providers?.google_live?.hangup_markers_enabled;
        const googleLiveMarkersEnabled =
            googleLiveMarkersEnabledRaw === true ? true : googleLiveMarkersEnabledRaw === false ? false : null;

        const pipelines = (config && typeof config === 'object') ? (config as any).pipelines : null;
        const pipelineEndCallOverrides: string[] = [];
        const pipelineModeOverrides: { name: string; mode: string }[] = [];
        const pipelineGuardrailOverrides: { name: string; enabled: boolean }[] = [];

        if (pipelines && typeof pipelines === 'object' && !Array.isArray(pipelines)) {
            Object.entries(pipelines).forEach(([name, pipeline]) => {
                const llmOpts = (pipeline as any)?.options?.llm;
                const end = llmOpts?.hangup_call_guardrail_markers?.end_call;
                if (Array.isArray(end) && end.length > 0) {
                    pipelineEndCallOverrides.push(name);
                }
                const mode = String(llmOpts?.hangup_call_guardrail_mode || '').trim();
                if (mode) {
                    pipelineModeOverrides.push({ name, mode });
                }
                const enabled = llmOpts?.hangup_call_guardrail;
                if (enabled === true || enabled === false) {
                    pipelineGuardrailOverrides.push({ name, enabled });
                }
            });
        }

        return {
            googleLiveMarkersEnabled,
            pipelineEndCallOverrides,
            pipelineModeOverrides,
            pipelineGuardrailOverrides,
        };
    }, [config]);

    const rememberRevision = (hasPolicy: boolean, revision: unknown) => {
        expectedRevision.current = !hasPolicy ? undefined : typeof revision === 'string' && revision ? revision : null;
    };
    const unconfirmed = (revision: unknown) => expectedRevision.current !== undefined &&
        (!expectedRevision.current || revision !== expectedRevision.current);
    const sharedSettings = 'The engine loaded the latest shared configuration. This does not confirm an earlier edit. Check the current caller rules before relying on them.';
    const mismatch = 'Caller verification is unconfirmed. Check the engine version and reload the latest settings before relying on these rules.';
    const policyBase = (next: unknown) => {
        const previous = settingsForm.savedValue?.caller_verification;
        return equalSettings(next, previous) ? {} : { caller_policy_base: previous ?? {} };
    };
    const stalePolicy = (error: unknown) => {
        const response = (error as { response?: { status: number; data?: { detail?: string } } })?.response;
        return response?.status === 409 && response.data?.detail === 'Caller verification changed. Reload settings before saving.';
    };

    const persistConfigNow = async (nextConfig: any) => {
        const ownsView = () => isMounted() && currentToken.current === token;
        setSaving(true);
        try {
            const sanitized = sanitizeConfigForSave(nextConfig);
            const saved = await axios.post(
                '/api/config/yaml',
                { content: yaml.dump(sanitized), form_save: true, ...policyBase(sanitized.caller_verification) },
                {
                    headers: { Authorization: `Bearer ${token}` },
                    timeout: 30000, // 30 second timeout
                }
            );
            if (!ownsView()) throw new Error(UNKNOWN_SAVE_STATUS);
            rememberRevision(sanitized.caller_verification !== undefined, saved.data?.caller_policy_revision);
            const latest = configRef.current;
            settingsForm.begin(nextConfig);
            if (!equalSettings(latest, nextConfig)) settingsForm.setValue(latest);
            cache.invalidate(TOOL_CONFIG_QUERIES);
            await refetch();
        } catch (error) {
            if (ownsView() && stalePolicy(error)) {
                cache.invalidate(TOOL_CONFIG_QUERIES);
                setRefreshConflict(true);
                throw new Error('Caller verification changed. Reload settings before saving.');
            }
            if (isMounted()) {
                setApplyStatus(UNKNOWN_SAVE_STATUS);
                setApplyUncertain(true);
            }
            throw new Error(UNKNOWN_SAVE_STATUS);
        } finally {
            if (isMounted()) setSaving(false);
        }
    };

    // A successful HTTP fallback is not engine truth. Require reachable, valid,
    // hashed state before allowing an uncertain operation to be retried.
    const refreshApplyStatus = async () => {
        const request = beginRead('tool-apply-status');
        if (!request) return;
        const current = () => request.isCurrent() && currentToken.current === token;
        setCheckingApplyStatus(true);
        try {
            const data = await refreshAndRead({
                headers: { Authorization: `Bearer ${token}` }, signal: request.signal, timeout: 15000,
            });
            if (!current()) return;
            if (data?.engine_reachable !== true || data.disk_config_valid !== true ||
                typeof data.running_config_hash !== 'string' || !data.running_config_hash ||
                typeof data.disk_config_hash !== 'string' || !data.disk_config_hash ||
                typeof data.restart_required !== 'boolean' || typeof data.apply_required !== 'boolean') {
                throw new Error('Current configuration status unavailable');
            }
            let message: string;
            if (data.caller_policy_confirmed === false || unconfirmed(data.caller_policy_revision)) message = mismatch;
            else if (data.restart_required) message = 'Current saved configuration requires an AI Engine restart.';
            else if (data.apply_required) message = 'Current saved configuration still needs Apply.';
            else if (data.running_config_hash === data.disk_config_hash) {
                message = expectedRevision.current === undefined && data.caller_policy_revision
                    ? sharedSettings : 'Current saved configuration is active. Save any remaining edits.';
            } else throw new Error('Configuration hashes have not converged');
            setApplyStatus(message);
            setApplyUncertain(false);
        } catch {
            // Preserve the unknown outcome and the operator's draft.
            if (current()) setApplyUncertain(true);
        } finally {
            if (current()) setCheckingApplyStatus(false);
            request.finish();
        }
    };

    async function handleSave() {
        if (saving || restartingEngine || applyUncertain || checkingApplyStatus) return;
        cancelRead('tool-apply-status');
        const ownsView = () => isMounted() && currentToken.current === token;
        setSaving(true);
        setApplyStatus(null);
        let configSaved = false;
        let receipt;
        let requestStarted = false;
        try {
            if (
                document.activeElement instanceof HTMLInputElement ||
                document.activeElement instanceof HTMLTextAreaElement
            ) {
                document.activeElement.blur();
            }
            const snapshot = configRef.current;
            const sanitized = sanitizeConfigForSave(snapshot);
            const content = yaml.dump(sanitized);
            requestStarted = true;
            const saved = await axios.post(
                '/api/config/yaml',
                { content, form_save: true, ...policyBase(sanitized.caller_verification) },
                {
                    headers: { Authorization: `Bearer ${token}` },
                    timeout: 30000,
                }
            );
            configSaved = true;
            if (!ownsView()) throw new Error(UNKNOWN_SAVE_STATUS);
            rememberRevision(sanitized.caller_verification !== undefined, saved.data?.caller_policy_revision);
            acceptedDraft.current = snapshot;
            receipt = settingsSaveResult(saved.data ?? {});
            if (!receipt.applyPlan) {
                const method = saved.data?.recommended_apply_method;
                if (method === 'none') receipt.applyPlan = { steps: [] };
                if (method === 'hot_reload' || method === 'restart')
                    receipt.applyPlan = {
                        steps: [
                            {
                                kind: method,
                                target: 'ai_engine',
                                waitsForCalls: method === 'restart',
                            },
                        ],
                    };
            }
            setBufferedInput(false);
            if (saved.data?.recommended_apply_method === 'hot_reload') {
                const applied = await axios.post(
                    '/api/system/containers/ai_engine/reload',
                    {},
                    {
                        headers: { Authorization: `Bearer ${token}` },
                        timeout: 30000,
                    }
                );
                if (!ownsView()) throw new Error(UNKNOWN_SAVE_STATUS);
                if (unconfirmed(applied.data?.caller_policy_revision)) {
                    setApplyStatus(mismatch);
                    toast.warning(mismatch);
                } else if (applied.data?.restart_required) {
                    setApplyStatus(
                        'Saved and partially applied. Restart the AI Engine to finish applying changes.'
                    );
                    toast.warning('Restart still required', { description: applied.data?.message });
                } else {
                    const generation = applied.data?.tool_generation;
                    const message = `Applied${generation ? ` as tool generation ${generation}` : ''}. New calls use it; active calls remain unchanged.`;
                    setApplyStatus(message);
                }
            } else {
                setApplyStatus(
                    saved.data?.recommended_apply_method === 'none'
                        ? 'Saved. No apply action is required.'
                        : 'Saved. A restart is required for these changes.'
                );
            }
            await refetch();
            return receipt;
        } catch (error) {
            if (!ownsView()) throw new Error(UNKNOWN_SAVE_STATUS);
            if (!configSaved && stalePolicy(error)) {
                cache.invalidate(TOOL_CONFIG_QUERIES);
                setRefreshConflict(true);
                throw new Error('Caller verification changed. Reload settings before saving.');
            }
            const detail = 'The request did not complete.';
            if (!requestStarted) {
                setApplyStatus('Configuration was not saved. Correct validation errors and retry.');
                throw new Error('Configuration was not saved. Check the settings and retry.');
            }
            setApplyStatus(configSaved ? UNKNOWN_APPLY_STATUS : UNKNOWN_SAVE_STATUS);
            setApplyUncertain(true);
            toast.warning('Could not confirm the save or apply outcome', { description: detail });
            if (configSaved) {
                await refreshApplyStatus();
                return receipt;
            }
            throw new Error(UNKNOWN_SAVE_STATUS);
        } finally {
            if (isMounted()) {
                setSaving(false);
                if (!ownsView() && requestStarted) {
                    setApplyStatus(configSaved ? UNKNOWN_APPLY_STATUS : UNKNOWN_SAVE_STATUS);
                    setApplyUncertain(true);
                }
            }
        }
    }

    const handleRestartAIEngine = async (force: boolean = false) => {
        const ownsView = () => isMounted() && currentToken.current === token;
        setRestartingEngine(true);
        try {
            const response = await axios.post(`/api/system/containers/ai_engine/restart?force=${force}`, {}, {
                headers: { Authorization: `Bearer ${token}` }
            });

            if (!ownsView()) return;
            if (showServiceRecovery(response.data)) return;
            if (response.data.status === 'warning') {
                const confirmForce = await confirm({
                    title: 'Force Restart?',
                    description: `${response.data.message}\n\nDo you want to force restart anyway? This may disconnect active calls.`,
                    confirmText: 'Force Restart',
                    variant: 'destructive'
                });
                if (confirmForce && ownsView()) {
                    setRestartingEngine(false);
                    return handleRestartAIEngine(true);
                }
                return;
            }

            if (response.data.status === 'degraded') {
                toast.warning('AI Engine restarted but may not be fully healthy', { description: response.data.output || 'Please verify manually' });
                return;
            }

            setApplyStatus('AI Engine restarted. Checking the active configuration.');
            await refreshApplyStatus();
        } catch (error: any) {
            if (ownsView()) {
                if (error.response?.status === 409) {
                    toast.error('Service operation refused', { description: serviceRefusalMessage(error.response?.data?.detail, error.message) });
                } else {
                    toast.error('Failed to restart AI Engine. Check the current service status.');
                }
            }
        } finally {
            if (isMounted()) {
                setRestartingEngine(false);
                if (!ownsView()) {
                    setApplyStatus(UNKNOWN_APPLY_STATUS);
                    setApplyUncertain(true);
                }
            }
        }
    };

    const handleApplyAIEngine = async () => {
        const ownsView = () => isMounted() && currentToken.current === token;
        if (applyUncertain || checkingApplyStatus) return;
        if (recommendedApplyMethod !== 'hot_reload') {
            await handleRestartAIEngine(false);
            return;
        }
        setRestartingEngine(true);
        try {
            const response = await axios.post('/api/system/containers/ai_engine/reload', {}, {
                headers: { Authorization: `Bearer ${token}` },
                timeout: 30000,
            });
            if (!ownsView()) return;
            if (unconfirmed(response.data?.caller_policy_revision)) {
                setApplyStatus(mismatch);
                toast.warning(mismatch);
            } else if (response.data?.restart_required) {
                setApplyStatus('Hot reload applied partially. Restart the AI Engine to finish applying changes.');
                toast.warning('Restart still required', { description: response.data?.message });
            } else if (expectedRevision.current === undefined && response.data?.caller_policy_revision) {
                setApplyStatus(sharedSettings);
            } else {
                const generation = response.data?.tool_generation;
                const message = `Applied${generation ? ` as tool generation ${generation}` : ''}. New calls use it; active calls remain unchanged.`;
                setApplyStatus(message);
                toast.success('Changes applied', { description: message });
            }
            await refetch();
        } catch (error: any) {
            if (ownsView()) {
                setApplyStatus(UNKNOWN_APPLY_STATUS);
                setApplyUncertain(true);
                toast.warning('Apply outcome could not be confirmed. Refresh the status before retrying.');
                await refreshApplyStatus();
            }
        } finally {
            if (isMounted()) {
                setRestartingEngine(false);
                if (!ownsView()) {
                    setApplyStatus(UNKNOWN_APPLY_STATUS);
                    setApplyUncertain(true);
                }
            }
        }
    };

    const mergeToolsConfig = (baseConfig: any, newToolsConfig: any) => {
        // Extract root-level settings that should not be nested under tools
        const {
            farewell_hangup_delay_sec,
            on_provider_failure,
            provider_failure_prompt,
            provider_failure_redirect_context,
            provider_failure_redirect_extension,
            provider_failure_redirect_priority,
            ...toolsOnly
        } = newToolsConfig;

        // P1 Fix: Preserve ALL existing tool entries that are not being explicitly updated.
        // This prevents silent config loss of custom/unknown tool entries.
        // Built-in tools that ToolForm manages: transfer, hangup_call, leave_voicemail, 
        // send_email_summary, request_transcript
        const builtInToolKeys = ['transfer', 'attended_transfer', 'cancel_transfer', 'hangup_call', 'leave_voicemail', 'send_email_summary', 'request_transcript', 'google_calendar', 'microsoft_calendar', 'calendly_calendar'];
        const existingTools = baseConfig.tools || {};
        const preservedTools: Record<string, any> = {};

        Object.entries(existingTools).forEach(([k, v]) => {
            // Preserve if:
            // 1. It's a phase-based HTTP tool (has kind and phase)
            // 2. It's NOT a built-in tool that ToolForm manages (those get updated from toolsOnly)
            const isPhaseHttpTool = v && typeof v === 'object' && (v as any).kind && (v as any).phase;
            const isBuiltInTool = builtInToolKeys.includes(k);

            if (isPhaseHttpTool || !isBuiltInTool) {
                // Only preserve if not being explicitly set in toolsOnly
                if (!(k in toolsOnly)) {
                    preservedTools[k] = v;
                }
            }
        });

        // Update both tools config and root-level call-behavior settings
        const updatedConfig = { ...baseConfig, tools: { ...preservedTools, ...toolsOnly } };
        if (farewell_hangup_delay_sec !== undefined) {
            updatedConfig.farewell_hangup_delay_sec = farewell_hangup_delay_sec;
        }
        if (on_provider_failure !== undefined) {
            updatedConfig.on_provider_failure = on_provider_failure;
        }
        if (provider_failure_prompt !== undefined) {
            updatedConfig.provider_failure_prompt = provider_failure_prompt;
        }
        if (provider_failure_redirect_context !== undefined) {
            updatedConfig.provider_failure_redirect_context = provider_failure_redirect_context;
        }
        if (provider_failure_redirect_extension !== undefined) {
            updatedConfig.provider_failure_redirect_extension = provider_failure_redirect_extension;
        }
        if (provider_failure_redirect_priority !== undefined) {
            updatedConfig.provider_failure_redirect_priority = provider_failure_redirect_priority;
        }
        return updatedConfig;
    };

    const updateToolsConfig = (newToolsConfig: any) => {
        setConfig((prev: any) => mergeToolsConfig(prev, newToolsConfig));
    };

    const updateToolsConfigAndSaveNow = async (newToolsConfig: any) => {
        if (refreshConflict || yamlError || configRead.error || applyUncertain || checkingApplyStatus) throw new Error('Refresh status before saving tool settings.');
        const nextConfig = mergeToolsConfig(configRef.current, newToolsConfig);
        setConfig(nextConfig);
        await persistConfigNow(nextConfig);
    };

    function resetDraft() {
        const latest = refreshConflict && !yamlError ? configRead.data?.config : settingsForm.savedValue;
        if (latest) {
            if (!equalSettings(latest.caller_verification, settingsForm.savedValue?.caller_verification)) {
                expectedRevision.current = undefined;
                setApplyStatus(null);
            }
            settingsForm.begin(latest);
            configRef.current = latest;
        }
        setBufferedInput(false);
        setRefreshConflict(false);
        setEditorVersion(version => version + 1);
    }

    if (loading) return <Skeleton/>;
    if (loadError) return (
        <div role="alert" className="space-y-4 p-6">
            <p>Unable to load the configuration. Retry before editing or saving tools.</p>
            <Button variant="secondary" type="button" onClick={() => void configRead.refetch()} className="px-3 py-2 rounded border border-border">Retry loading tools</Button>
        </div>
    );
    if (yamlError && !dirty && !httpEditing && !bufferedInput) {
        return (
            <div className="space-y-4 p-6">
                <YamlErrorBanner error={yamlError} />
                <div className="flex items-center justify-between rounded-md border border-red-500/30 bg-red-500/10 p-4 text-red-700 dark:text-red-400">
                    <div className="flex items-center">
                        <AlertCircle className="mr-2 h-5 w-5" />
                        Tools editing is disabled while `config/ai-agent.yaml` has YAML errors. Fix the YAML and reload.
                    </div>
                    <Button variant="secondary"
                        onClick={() => window.location.reload()}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-red-500 text-white hover:bg-red-600 font-medium"
                    >
                        Reload
                    </Button>
                </div>
            </div>
        );
    }

    return (
        <div className="space-y-6">
            <div ref={headingRef}>
                <PageHeader
                    title={selectedTool?.title ?? 'Tools'}
                    description={selectedTool ? selectedTool.description + '. Agent access is managed in Agents.' : undefined}
                    actions={activePhase !== 'catalog' && !httpEditing && (<div className="flex flex-wrap items-center gap-2">
                        {!selectedSection&&<Button variant="secondary" type="button" onClick={() => selectSection('defaults')}>Tool defaults</Button>}<SaveBar
                            dirty={dirty || bufferedInput}
                            saving={saving || settingsForm.saving}
                            lastResult={settingsForm.lastResult}
                            error={applyStatus ? undefined : settingsForm.error}
                            disabled={Boolean(configRead.error || yamlError) || refreshConflict || restartingEngine || applyUncertain || checkingApplyStatus}
                            applyHint={restartRequired || recommendedApplyMethod === 'restart' ? 'Restart needed, waits for active calls' : 'Applies to new calls'}
                            onSave={() => void settingsForm.save()}
                            onReset={resetDraft}
                        />{!selectedSection&&<Button aria-label="Add custom tool" onClick={addCustom} disabled={saving||settingsForm.saving}>+ Add custom tool</Button>}</div>
                    )}
                />
                {!selectedTool&&<div className="mt-2 flex items-center gap-2 text-xs text-muted-foreground tabular-nums"><span aria-hidden="true" className="h-2 w-2 rounded-full bg-muted-foreground"/><ToolDirectoryCounts config={config}/></div>}
            </div>
            {!selectedSection && !httpEditing && <ToolDirectoryTabs/>}
            {dirty && <p role="status" className="text-sm text-muted-foreground">Unsaved changes</p>}
            {yamlError && <YamlErrorBanner error={yamlError}/>}
            {Boolean(configRead.error) && <div role="alert">Could not refresh the configuration. Your draft is still open. <Button variant="secondary" onClick={()=>void configRead.refetch()}>Retry loading tools</Button></div>}
            {refreshConflict && <p role="alert">The saved configuration changed. Reset to load it before making further changes.</p>}
            {(applyRequired || restartRequired) && (
                <div className="bg-orange-500/15 border-orange-500/30 border text-yellow-800 dark:text-yellow-500 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        <span>
                            {recommendedApplyMethod === 'hot_reload'
                                ? 'Saved tool changes are ready to apply to new calls. Active calls will remain unchanged.'
                                : 'Some saved configuration changes require an AI Engine restart to take effect.'}
                            {stateStale && ' Status refresh failed; showing the last known action.'}
                        </span>
                    </div>
                    <Button variant="secondary"
                        onClick={handleApplyAIEngine}
                        disabled={restartingEngine || saving || applyUncertain || checkingApplyStatus}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-orange-500 text-white hover:bg-orange-600 font-medium disabled:opacity-50"
                    >
                        {restartingEngine ? (
                            <Loader2 className="w-3 h-3 mr-1.5 animate-spin" />
                        ) : (
                            <RefreshCw className="w-3 h-3 mr-1.5" />
                        )}
                        {restartingEngine
                            ? (recommendedApplyMethod === 'hot_reload' ? 'Applying...' : 'Restarting...')
                            : (recommendedApplyMethod === 'hot_reload' ? 'Apply Changes' : 'Restart AI Engine')}
                    </Button>
                </div>
            )}
            {stateStale && !applyRequired && !restartRequired && (
                <div className="bg-yellow-500/10 border-yellow-500/30 border text-yellow-800 dark:text-yellow-500 p-3 rounded-md flex items-center">
                    <AlertCircle className="w-5 h-5 mr-2" />
                    Unable to refresh the AI Engine apply status. No pending action is known; retry after connectivity recovers.
                </div>
            )}
            {applyStatus && (
                <div className="rounded-md border border-border bg-muted/30 px-4 py-3 text-sm text-muted-foreground">
                    <span role="status">{applyStatus}</span>
                    {applyUncertain && <Button variant="secondary" type="button" disabled={checkingApplyStatus || saving || restartingEngine} onClick={() => void refreshApplyStatus()} className="ml-3 px-3 py-1 border rounded disabled:opacity-50">
                        {checkingApplyStatus ? 'Checking status…' : 'Refresh status'}
                    </Button>}
                </div>
            )}
            <div hidden={!!selectedSection || httpEditing || activePhase === 'catalog'} className="space-y-6">
                <div className="flex flex-wrap items-center gap-3">
                    <div className="relative min-w-[16rem] flex-1">
                        <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                        <TextInput aria-label="Search tools" placeholder="Search tools…" value={query} onChange={event => setQuery(event.target.value)} className="w-full pl-9" />
                    </div>
                    {activePhase === 'in_call' && <span className="text-xs text-muted-foreground">Defaults for every agent · which agent may use a tool is set in Agents → Tools</span>}
                </div>
                {activePhase === 'in_call' && <CallerVerificationPanel
                    value={config.caller_verification}
                    tools={toolCatalog.map(tool => tool.name)}
                    disabled={Boolean(configRead.error || yamlError) || saving || settingsForm.saving || refreshConflict || restartingEngine || applyUncertain || checkingApplyStatus}
                    onChange={next => setConfig({ ...configRef.current, caller_verification: next })}
                />}
                {activePhase === 'in_call' && <div className="rounded-xl border bg-card px-4 py-2"><ToolList config={config.tools || {}} query={query} onSelect={selectSection} /></div>}
            </div>

            <div hidden={!selectedSection}>
                <Button variant="secondary" type="button" onClick={() => setSelectedSection(null)} className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground mb-5"><ArrowLeft className="h-4 w-4" /> Back to tools</Button>
                <fieldset disabled={saving} key={editorVersion} onChangeCapture={()=>setBufferedInput(true)} className="min-w-0">
                    <ToolForm
                        section={selectedSection ?? 'defaults'}
                        config={{
                            ...(config.tools || {}),
                            farewell_hangup_delay_sec: config.farewell_hangup_delay_sec,
                            on_provider_failure: config.on_provider_failure,
                            provider_failure_prompt: config.provider_failure_prompt,
                            provider_failure_redirect_context: config.provider_failure_redirect_context,
                            provider_failure_redirect_extension: config.provider_failure_redirect_extension,
                            provider_failure_redirect_priority: config.provider_failure_redirect_priority,
                        }}
                        contexts={config.contexts || {}}
                        hangupUsage={hangupUsage}
                        onChange={updateToolsConfig}
                        onContextsChange={newContexts => setConfig((prev: any) => ({ ...prev, contexts: newContexts }))}
                        onSaveNow={updateToolsConfigAndSaveNow}
                    />
                </fieldset>
            </div>

            {(['pre_call', 'in_call', 'post_call'] as const).map(phase => (
                <div key={phase} hidden={!!selectedSection || activePhase !== phase}>
                    <fieldset disabled={saving} className="min-w-0">
                        <HTTPToolForm
                            presentation="page"
                            addRequest={addRequests[phase]}
                            onEditingChange={setHttpEditing}
                            query={query}
                            config={(phase === 'in_call' ? config.in_call_tools : config.tools) || {}}
                            onChange={newTools => setConfig((prev: any) => ({ ...prev, [phase === 'in_call' ? 'in_call_tools' : 'tools']: newTools }))}
                            phase={phase}
                            contexts={config.contexts}
                        />
                    </fieldset>
                </div>
            ))}
            {!selectedSection && !httpEditing && activePhase !== 'catalog' && <p className="text-xs text-muted-foreground">Configure tools here. Choose which tools each agent can use in Agents.</p>}
            {activePhase === 'catalog' && (
                <ConfigCard>
                        <div className="space-y-4">
                            <div className="flex flex-wrap items-center gap-3">
                                <div className="relative min-w-[16rem] flex-1">
                                    <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground" aria-hidden="true" />
                                    <TextInput
                                        type="text"
                                        className="w-full pl-10"
                                        aria-label="Search catalog"
                                        placeholder="Search tools (name, description, phase, source)…"
                                        value={toolCatalogQuery}
                                        onChange={(e) => setToolCatalogQuery(e.target.value)}
                                    />
                                </div>
                                <span className="text-xs text-muted-foreground tabular-nums">Read-only · every tool registered in the AI Engine (built-in, HTTP, MCP) · {(toolCatalog || []).length} tools</span>
                                <Button variant="secondary"
                                    type="button"
                                    onClick={fetchToolCatalog}
                                    disabled={toolCatalogLoading}
                                >
                                    {toolCatalogLoading && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
                                    Refresh
                                </Button>
                            </div>

                            {toolCatalogError && (
                                <div className="rounded-md border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-700 dark:text-red-400">
                                    {toolCatalogError}
                                </div>
                            )}

                            <div className="overflow-x-auto border border-border rounded-md">
                                <table className="w-full text-sm">
                                    <thead className="bg-secondary/40 text-xs uppercase text-muted-foreground">
                                        <tr>
                                            <th className="text-left px-3 py-2 w-10"></th>
                                            <th className="text-left px-3 py-2">Tool</th>
                                            <th className="text-left px-3 py-2">Phase</th>
                                            <th className="text-left px-3 py-2">Source</th>
                                            <th className="text-right px-3 py-2 w-16">Params</th>
                                            <th className="text-left px-3 py-2">Description</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {(() => {
                                            const q = toolCatalogQuery.trim().toLowerCase();
                                            const filtered = (toolCatalog || [])
                                                .filter((t) => {
                                                    if (!q) return true;
                                                    const hay = [
                                                        t.name,
                                                        t.description,
                                                        t.phase,
                                                        t.source,
                                                        t.category,
                                                    ]
                                                        .filter(Boolean)
                                                        .join(' ')
                                                        .toLowerCase();
                                                    return hay.includes(q);
                                                })
                                                .sort((a, b) => a.name.localeCompare(b.name));

                                            if (toolCatalogLoading && filtered.length === 0) {
                                                return (
                                                    <tr>
                                                        <td className="px-3 py-3" colSpan={6}>
                                                            <div className="flex items-center text-muted-foreground">
                                                                <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                                                                Loading tool catalog...
                                                            </div>
                                                        </td>
                                                    </tr>
                                                );
                                            }

                                            if (filtered.length === 0) {
                                                return (
                                                    <tr>
                                                        <td className="px-3 py-3 text-muted-foreground" colSpan={6}>
                                                            No tools match this search.
                                                        </td>
                                                    </tr>
                                                );
                                            }

                                            return filtered.flatMap((t) => {
                                                const expanded = !!toolCatalogExpanded[t.name];
                                                const params = Array.isArray(t.parameters) ? t.parameters : [];
                                                return [
                                                    (
                                                        <tr key={t.name} className="border-t border-border align-top">
                                                            <td className="px-3 py-2">
                                                                <Button variant="ghost" size="sm"
                                                                    type="button"
                                                                    className="text-muted-foreground hover:text-foreground"
                                                                    onClick={() => setToolCatalogExpanded((prev) => ({ ...prev, [t.name]: !expanded }))}
                                                                    aria-label={expanded ? 'Collapse tool details' : 'Expand tool details'}
                                                                >
                                                                    {expanded ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                                                                </Button>
                                                            </td>
                                                            <td className="px-3 py-2 font-medium text-foreground whitespace-nowrap">
                                                                {t.name}
                                                                {t.is_global ? (
                                                                    <span className="ml-2 text-[10px] px-1.5 py-0.5 rounded border border-border bg-secondary/40 text-muted-foreground">
                                                                        global
                                                                    </span>
                                                                ) : null}
                                                            </td>
                                                            <td className="px-3 py-2 whitespace-nowrap">{t.phase ? <StatusBadge>{t.phase}</StatusBadge> : '-'}</td>
                                                            <td className="px-3 py-2 text-muted-foreground whitespace-nowrap">{t.source || 'unknown'}</td>
                                                            <td className="px-3 py-2 text-muted-foreground text-right tabular-nums">{params.length}</td>
                                                            <td className="max-w-0 w-full px-3 py-2 text-foreground/90"><span className="block truncate" title={t.description || undefined}>{t.description || '-'}</span></td>
                                                        </tr>
                                                    ),
                                                    expanded ? (
                                                        <tr key={`${t.name}-details`} className="border-t border-border bg-secondary/20">
                                                            <td className="px-3 py-2" colSpan={6}>
                                                                {params.length === 0 ? (
                                                                    <div className="text-xs text-muted-foreground">No parameters.</div>
                                                                ) : (
                                                                    <div className="space-y-2">
                                                                        <div className="text-xs font-semibold text-muted-foreground uppercase tracking-wider">Parameters</div>
                                                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                                                                            {params.map((p) => (
                                                                                <div key={`${t.name}-${p.name}`} className="rounded border border-border bg-background/60 p-2">
                                                                                    <div className="flex items-center justify-between">
                                                                                        <div className="text-xs font-medium text-foreground">
                                                                                            {p.name}{p.required ? <span className="ml-1 text-red-500">*</span> : null}
                                                                                        </div>
                                                                                        <div className="text-[10px] text-muted-foreground">{p.type}</div>
                                                                                    </div>
                                                                                    <div className="text-xs text-muted-foreground mt-1">{p.description || '-'}</div>
                                                                                </div>
                                                                            ))}
                                                                        </div>
                                                                    </div>
                                                                )}
                                                            </td>
                                                        </tr>
                                                    ) : null,
                                                ].filter(Boolean) as any;
                                            });
                                        })()}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    </ConfigCard>
            )}

        </div>
    );
};

export default ToolsPage;
