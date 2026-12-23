import { Link } from 'react-router-dom';
import { showServiceRecovery, serviceRefusalMessage } from '../../utils/serviceRecovery';
import { InheritedField, SetPerAgentNotice, omitUnusedText, useTextOwnership } from '@/components/config/SetPerAgentNotice';
import { envString, envStrings, isSecretMarker, type EnvValue } from '../../utils/envValue';
import { useRef, useState, type ReactNode } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import yaml from 'js-yaml';
import { AlertCircle, RefreshCw, Loader2 } from 'lucide-react';
import { YamlErrorBanner, YamlErrorInfo } from '../../components/ui/YamlErrorBanner';
import { ConfigSection } from '../../components/ui/ConfigSection';
import { ConfigCard } from '../../components/ui/ConfigCard';
import { FormInput } from '../../components/ui/FormComponents';
import { sanitizeConfigForSave } from '../../utils/configSanitizers';
import { localAIStatusFromLiveSnapshot, savedPipelineLLM, useExpiringPipelineLLM, type PipelineLLM } from '../../utils/liveStatus';
import { useRestartRequired } from '../../hooks/useRestartRequired';

import {PageHeader} from '../../components/ui/PageHeader';
import {SaveBar} from '../../components/ui/SaveBar';
import {Field} from '../../components/ui/Field';
import {SecretInput} from '../../components/ui/SecretInput';
import {providerKeyFields} from '../../components/config/connectionFields';
import {Select} from '../../components/ui/Select';
import {TextArea} from '../../components/ui/TextArea';
import {TextInput} from '../../components/ui/TextInput';
import {useSettingsForm, type SaveResult} from '../../hooks/useSettingsForm';
import {settingsSaveResult, type SettingsResponse} from '../../hooks/settingsSaveResult';
import {useQueryStore} from '../../lib/query';

type Draft = {config: Record<string, any>; env: Record<string, EnvValue>; replacements: Record<string,string>; partial: boolean};
type Part = 'yaml' | 'env';
type WrittenPart = {body: string; result: SaveResult};
const affectedQueries = ['providers','pipelines','tools','agents','changes','home'];

const CHAT_FORMAT_OPTIONS = [
    { value: '', label: '(Legacy Phi-style — no chat template)' },
    { value: 'chatml', label: 'ChatML (Phi-3, Qwen, Hermes, TinyLlama, Command-R)' },
    { value: 'llama-3', label: 'Llama 3 (Llama 3.x family)' },
    { value: 'mistral-instruct', label: 'Mistral Instruct (Mistral, Nemo)' },
    { value: 'gemma', label: 'Gemma (Google Gemma 2)' },
    { value: 'functionary-v2', label: 'Functionary v2 (tool-calling tuned)' },
];

function FallbackTextField({always,name,children}: {always:boolean;name:string;children:ReactNode}) {
    return always ? <>{children}</> : <InheritedField name={name}>{children}</InheritedField>;
}

// Runtime remains an alias for existing callers; Models hosts the local scope.
const LLMPage = ({scope = 'all', agentCount}: {scope?: 'all' | 'defaults' | 'local' | 'runtime'; agentCount?: number}) => {
    const showDefaults = scope === 'all' || scope === 'defaults';
    const showLocal = scope !== 'defaults';
    const [yamlError, setYamlError] = useState<YamlErrorInfo | null>(null);
    const written = useRef<Partial<Record<Part, WrittenPart>>>({});
    const store = useQueryStore();
    const ownership = useTextOwnership();
    const report = ownership.error ? undefined : ownership.data;
    const { restartRequired, refetch } = useRestartRequired();
    const [restartingEngine, setRestartingEngine] = useState(false);
    const [localCapability, setLocalCapability] = useState<any>(null);
    const [localConnected, setLocalConnected] = useState(false);
    const [localAIState, setLocalAIState] = useState('unknown');
    const [optionalLLM, setOptionalLLM] = useState<PipelineLLM | null>(null);
    const inTime = useExpiringPipelineLLM(optionalLLM);
    const unconfirmed = optionalLLM && !inTime;

    const form = useSettingsForm<Draft>({
        load: readSettings,
        save: saveSettings,
        acceptedValue: submitted => ({
            ...submitted, partial:false, replacements:{}, env:{...submitted.env,
                ...Object.fromEntries(Object.entries(submitted.replacements).map(([key,value])=>[key,{set:Boolean(value)}]))},
        }),
        invalidate: affectedQueries,
    });
    const config = form.value?.config ?? {};
    const env = form.value?.env ?? {};
    const setConfig = (config: Draft['config']) => form.setValue(previous=>({...previous, config}));
    const updateEnv = (key:string, value:string) =>
        form.setValue(previous=>({...previous,env:{...previous.env,[key]:value}}));

    function promptingCredential(key:string, label:string) {
        if (!isSecretMarker(env[key])) return null;
        if (Object.prototype.hasOwnProperty.call(providerKeyFields(config.providers),key)) {
            return <p className="text-sm">This setting supplies a provider credential. <a href="/providers" className="underline">Manage provider API keys</a></p>;
        }
        return <SecretInput name={key} label={label+' credential'} value={form.value?.replacements[key] ?? env[key]}
            onChange={value=>form.setValue(previous=>({...previous,replacements:{...previous.replacements,[key]:value}}))}/>;
    }

    async function readSettings(): Promise<Draft> {
        const started = performance.now();
        const [yamlRes, liveStatusRes, healthRes, envRes] = await Promise.allSettled([
            axios.get('/api/config/yaml'), scope === 'defaults' ? Promise.resolve({data:{}}) : axios.get('/api/system/live-status'),
            scope === 'defaults' ? Promise.resolve({data:{}}) : axios.get('/api/system/health'), scope === 'defaults' ? Promise.resolve({data:{}}) : axios.get('/api/config/env'),
        ]);
        if (yamlRes.status !== 'fulfilled' || envRes.status !== 'fulfilled') {
            throw new Error('Could not load LLM configuration. Try again.');
        }
        const live = liveStatusRes.status === 'fulfilled' ? localAIStatusFromLiveSnapshot(liveStatusRes.value.data, performance.now() - started) : null;
        const local = healthRes.status === 'fulfilled' ? healthRes.value.data?.local_ai_server : undefined;
        setLocalConnected(live?.connected === true || local?.status === 'connected');
        const proof = live?.connected ? savedPipelineLLM(live.details) : null;
        setOptionalLLM(proof);
        const expired = live?.details?.pipeline_llm?.builtin_llm_needed === false
            && live.details.models?.llm?.loaded === false && !proof;
        setLocalAIState(live?.connected ? (expired ? 'degraded' : live.state) : local?.status ?? live?.state ?? 'unknown');
        setLocalCapability((live?.connected ? live.details : local?.details)?.models?.llm?.tool_capability ?? null);
        setYamlError(yamlRes.value.data.yaml_error ?? null);
        const values = envRes.value.data ?? {};
        const env = Object.fromEntries(['LOCAL_LLM_CHAT_FORMAT','LOCAL_LLM_VOICE_PREAMBLE']
            .filter(key=>key in values).map(key=>[key,values[key]]));
        let config;
        try {
            config = yamlRes.value.data.yaml_error ? {} : yaml.load(yamlRes.value.data.content) || {};
        } catch {
            throw new Error('Could not load LLM configuration. Check the YAML file and try again.');
        }
        written.current = {};
        return {config, env, replacements:{}, partial:false};
    }

    async function writePart(part:Part, body:Record<string,string|boolean>): Promise<SaveResult> {
        const serialized = JSON.stringify(body);
        const previous = written.current[part];
        if (previous?.body === serialized) return previous.result;
        const response = await axios.post<SettingsResponse>(`/api/config/${part}`, body);
        const result = settingsSaveResult(response.data);
        written.current[part] = {body:serialized,result};
        return result;
    }

    async function saveSettings(draft:Draft): Promise<SaveResult> {
        const sanitized = sanitizeConfigForSave(draft.config);
        const payload = scope === 'defaults' ? sanitized : omitUnusedText(sanitized,report);
        if (scope === 'defaults') {
            const result = await writePart('yaml', {content:yaml.dump(payload), form_save:true, ...(payload !== sanitized && {preserve_agent_text:true})});
            written.current = {};
            return result;
        }
        const [yamlSave, envSave] = await Promise.allSettled([
            writePart('yaml', {content:yaml.dump(payload), form_save:true, ...(payload !== sanitized && {preserve_agent_text:true})}),
            writePart('env', {...envStrings(draft.env),...draft.replacements}),
        ]);
        if (yamlSave.status==='fulfilled' || envSave.status==='fulfilled') await refetch();
        if (yamlSave.status==='rejected' || envSave.status==='rejected') {
            if (yamlSave.status==='fulfilled' || envSave.status==='fulfilled') {
                // A remote branch changed. Reset must now reload both authoritative representations.
                form.setValue(previous=>({...previous,partial:true}));
                store.invalidate(affectedQueries);
            }
            const yamlState = yamlSave.status==='fulfilled' ? 'saved' : 'failed';
            const envState = envSave.status==='fulfilled' ? 'saved' : 'failed';
            throw new Error(`YAML ${yamlState}, environment ${envState}. Review your changes and retry.`);
        }
        written.current = {};
        const results = [yamlSave.value, envSave.value];
        const plans = results.flatMap(result=>result.applyPlan ? [result.applyPlan] : []);
        return {
            revisions:results.flatMap(result=>result.revisions ?? []),
            history:results.some(result=>result.history==='unavailable') ? 'unavailable' : undefined,
            applyPlan:plans.length ? {steps:plans.flatMap(plan=>plan.steps)} : undefined,
        };
    }

    const handleReloadAIEngine = async (force: boolean = false) => {
        setRestartingEngine(true);
        try {
            // Use restart to ensure all changes are picked up
            const response = await axios.post(`/api/system/containers/ai_engine/restart?force=${force}`);

            if (showServiceRecovery(response.data)) return;
            if (response.data.status === 'warning') {
                if (!force) {
                    const confirmForce = window.confirm(
                        `${response.data.message}\n\nDo you want to force restart anyway? This may disconnect active calls.`
                    );
                    if (confirmForce) {
                        await handleReloadAIEngine(true);
                    }
                    return;
                }
                toast.warning(response.data.message, { description: 'Force restart is still blocked.' });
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

    const updateLLMConfig = (field: string, value: any) => {
        setConfig({
            ...config,
            llm: {
                ...config.llm,
                [field]: value
            }
        });
    };

    const updateLocalProviderConfig = (field: string, value: any) => {
        const providers = config.providers || {};
        const local = providers.local || {};
        setConfig({
            ...config,
            providers: {
                ...providers,
                local: {
                    ...local,
                    [field]: value
                }
            }
        });
    };

    if (form.loading) return <div className="p-8 text-center text-muted-foreground">Loading configuration...</div>;

    if (!form.value) return <div role="alert" className="space-y-3 p-6">
        <p>{form.error instanceof Error ? form.error.message : 'Could not load LLM configuration.'}</p>
        <button type="button" onClick={()=>void form.reload()}>Try again</button>
    </div>;

    if (yamlError) return (
        <div className="space-y-6">
            <YamlErrorBanner error={yamlError} />
        </div>
    );

    const llmConfig = config.llm || {};
    const localProviderConfig = config.providers?.local || {};
    const configuredToolPolicy = String(localProviderConfig.tool_call_policy || 'auto').trim().toLowerCase();
    const toolCapabilityLevel = String(localCapability?.level || 'unknown').trim().toLowerCase();
    const resolvedToolPolicy = configuredToolPolicy !== 'auto'
        ? configuredToolPolicy
        : (toolCapabilityLevel === 'strict' ? 'strict' : toolCapabilityLevel === 'none' ? 'off' : 'compatible');
    const policyMismatchWarning = (
        configuredToolPolicy !== 'auto' &&
        ((configuredToolPolicy === 'strict' && toolCapabilityLevel === 'none') ||
            (configuredToolPolicy === 'off' && toolCapabilityLevel === 'strict'))
    );

    return (
        <div className="space-y-6">
            {scope !== 'defaults' && restartRequired && (
                <div className="bg-orange-500/15 border-orange-500/30 border text-yellow-800 dark:text-yellow-500 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        LLM configuration changes require an AI Engine restart to take effect.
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

            <PageHeader eyebrow={scope === 'local' || scope === 'defaults' ? undefined : 'Settings'} title={scope === 'defaults' ? 'Agent defaults' : scope === 'runtime' ? 'Runtime defaults' : scope === 'local' ? 'Local LLM' : 'LLM Defaults'}
                description={scope === 'defaults' ? 'Fallbacks used when an agent leaves a field empty. Every agent can set its own greeting and prompt. Moved here from LLM Defaults.' : scope === 'local' ? 'Prompting and tool calling for the local language model. The local AI server reads them after a restart.' : 'Set default parameters for Large Language Model interactions.'}
                actions={<SaveBar dirty={form.dirty} saving={form.saving} error={form.error} lastResult={form.lastResult} applyHint={scope === 'defaults' ? 'Applies to new calls' : undefined}
                    onSave={()=>{void form.save();}} onReset={()=>{if (form.value?.partial) void form.reload(); else form.reset();}}/>}/>
            <fieldset className="min-w-0 space-y-6" disabled={form.saving}>
            {scope === 'runtime' && <p className="text-sm text-muted-foreground"><Link to="/agents?tab=defaults" className="text-brand-text underline">Greeting and prompt fallbacks moved to Agents → Defaults →</Link></p>}
            {showDefaults && <DefaultsSection plain={scope === 'defaults'}>
                <ConfigCard>
                    <div className="space-y-6">
                        <p className="text-xs text-muted-foreground">Greetings and prompts are visible in configuration. AVA does not scan free text in prompts, lead variables or call metadata for credentials. Keep credentials in dedicated credential fields.</p>
                        <SetPerAgentNotice prefix="llm" existing report={scope === 'defaults' ? undefined : report} intro={scope !== 'defaults'}>
                        <FallbackTextField always={scope === 'defaults'} name="initial_greeting"><FormInput
                            label={scope === 'defaults' ? 'Initial greeting (fallback)' : 'Initial Greeting'}
                            value={llmConfig.initial_greeting || ''}
                            onChange={(e) => updateLLMConfig('initial_greeting', e.target.value)}
                            placeholder="Hello, how can I help you today?"
                            tooltip="The first message spoken by the AI when the call starts."
                        /></FallbackTextField>
                        {scope === 'defaults' && <div className="flex gap-1 text-xs text-muted-foreground"><p>{report ? <>Used by {report.usage['llm.initial_greeting']?.length ?? 0} of {agentCount ?? '—'} agents that have no greeting of their own. {(report.usage['llm.initial_greeting'] || []).map((agent,index)=><span key={agent.slug}>{index > 0 && ', '}<Link className="text-brand-text underline" to={'/agents/'+encodeURIComponent(agent.slug)+'/edit?section=conversation'}>{agent.display_name}</Link></span>)}</> : 'Agent usage is unavailable.'}</p></div>}
                        <FallbackTextField always={scope === 'defaults'} name="prompt"><div className="space-y-2">
                            <Field label={scope === 'defaults' ? 'System prompt (fallback)' : 'System Prompt'} help={
                                        <>
                                            <strong>System Prompt</strong> — core instructions defining the AI's persona, role, and behavior. Sent as the <code>system</code> message at the start of every conversation.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>Overridden by an agent's <code>prompt</code> when one is matched.</li>
                                                <li>Keep it focused; long prompts eat into the LLM context window.</li>
                                            </ul>
                                        </>
                                    }>
                            <TextArea
                                className="flex min-h-[120px] w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
                                value={llmConfig.prompt || ''}
                                onChange={(e) => updateLLMConfig('prompt', e.target.value)}
                                placeholder="You are a helpful AI assistant..."
                            />
                            </Field>
                            {scope !== 'defaults' && <p className="text-xs text-muted-foreground">
                                The core personality and instructions for the AI.
                            </p>}
                        </div></FallbackTextField>
                        {scope === 'defaults' && <div className="flex gap-1 text-xs text-muted-foreground"><p>{report ? <>Used by {report.usage['llm.prompt']?.length ?? 0} of {agentCount ?? '—'} agents that have no prompt of their own. {(report.usage['llm.prompt'] || []).map((agent,index)=><span key={agent.slug}>{index > 0 && ', '}<Link className="text-brand-text underline" to={'/agents/'+encodeURIComponent(agent.slug)+'/edit?section=conversation'}>{agent.display_name}</Link></span>)}</> : 'Agent usage is unavailable.'}</p></div>}
                        </SetPerAgentNotice>
                    </div>
                </ConfigCard>
            </DefaultsSection>}

            {showLocal && <>
            <ConfigSection title="Local LLM Prompting" description="Chat template and voice preamble for the local LLM (llama-cpp). Requires local_ai_server restart.">
                <ConfigCard>
                    <div className="space-y-6">
                        <div className="space-y-2">
                            <Field label="Chat Format" help={
                                        <>
                                            <strong>Chat Format</strong> — the prompt template <code>llama-cpp-python</code> uses for <code>create_chat_completion()</code>. Each model family expects a specific format (special tokens, role markers).
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>Auto-set when you pick a model on the Models page.</li>
                                                <li>Wrong format = garbled / looping output.</li>
                                                <li>Leave empty for legacy raw Phi-style prompting.</li>
                                            </ul>
                                        </>
                                    }>
                            <TextInput list="local-chat-formats" disabled={isSecretMarker(env.LOCAL_LLM_CHAT_FORMAT)}
                                placeholder="Choose or enter a chat format" value={envString(env.LOCAL_LLM_CHAT_FORMAT)}
                                onChange={e=>updateEnv('LOCAL_LLM_CHAT_FORMAT',e.target.value)}/>
                            </Field>
                            <datalist id="local-chat-formats">{CHAT_FORMAT_OPTIONS.filter(option=>option.value).map(option=>
                                <option key={option.value} value={option.value}>{option.label}</option>)}</datalist>
                            {promptingCredential('LOCAL_LLM_CHAT_FORMAT','Chat Format')}
                            <p className="text-xs text-muted-foreground">
                                Determines the prompt template used by <code>create_chat_completion()</code>.
                                Auto-set when selecting a model on the Models page. Leave empty for legacy Phi-style raw prompting.
                            </p>
                        </div>
                        <div className="space-y-2">
                            <Field label="Voice Preamble" help={
                                        <>
                                            <strong>Voice Preamble</strong> — meta-instructions prepended to the system prompt so the local LLM produces voice-friendly output.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>No markdown / bullets / headings (TTS would read them literally).</li>
                                                <li>Encourages short, conversational replies.</li>
                                                <li>Applied on every call for the local provider.</li>
                                            </ul>
                                        </>
                                    }>
                            <TextArea
                                className="flex min-h-[100px] w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
                                disabled={isSecretMarker(env.LOCAL_LLM_VOICE_PREAMBLE)}
                                value={envString(env.LOCAL_LLM_VOICE_PREAMBLE)}
                                onChange={(e) => updateEnv('LOCAL_LLM_VOICE_PREAMBLE', e.target.value)}
                                placeholder="You are a voice assistant on a phone call. Keep responses short and conversational. Do not use markdown, bullet points, numbered lists, or any visual formatting. Speak naturally as if talking to someone on the phone."
                            />
                            </Field>
                            {promptingCredential('LOCAL_LLM_VOICE_PREAMBLE','Voice Preamble')}
                            <p className="text-xs text-muted-foreground">
                                Meta-instructions prepended to the system prompt so local LLMs produce voice-friendly output
                                (no markdown, concise, natural speech). Applied to every call.
                            </p>
                        </div>
                    </div>
                </ConfigCard>
            </ConfigSection>

            <ConfigSection title="Local Tool Calling" description="Full-local provider tool execution policy and structured gateway controls.">
                <ConfigCard>
                    <div className="space-y-4">
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <div className="space-y-2">
                                <Field label="Tool Policy Override" help={
                                            <>
                                                <strong>Tool Policy Override</strong> — how aggressively the full-local provider attempts tool calls.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li><code>auto</code> — pick based on model capability probe (recommended).</li>
                                                    <li><code>strict</code> — only structured tool-decision path.</li>
                                                    <li><code>compatible</code> — structured + parser/repair fallback for weaker models.</li>
                                                    <li><code>off</code> — disable model tool execution entirely.</li>
                                                </ul>
                                            </>
                                        }>
                            <Select
                                    className="w-full p-2 rounded border border-input bg-background"
                                    value={configuredToolPolicy || 'auto'}
                                    onChange={(e) => updateLocalProviderConfig('tool_call_policy', e.target.value)}
                                >
                                    <option value="auto">Auto (recommended)</option>
                                    <option value="strict">Strict</option>
                                    <option value="compatible">Compatible</option>
                                    <option value="off">Off</option>
                                </Select>
                            </Field>
                                <p className="text-xs text-muted-foreground">
                                    Auto resolves from model capability. Override only when testing model-specific behavior.
                                </p>
                                <div className="rounded border border-border bg-muted/20 p-2 text-xs text-muted-foreground space-y-1">
                                    <p><span className="font-medium text-foreground">Auto:</span> Uses capability probe result (`strict`, `partial`, `none`).</p>
                                    <p><span className="font-medium text-foreground">Strict:</span> Requires structured tool decision path for full-local calls.</p>
                                    <p><span className="font-medium text-foreground">Compatible:</span> Structured decision with parser/repair fallback for weaker models.</p>
                                    <p><span className="font-medium text-foreground">Off:</span> Disables model tool execution for full-local provider.</p>
                                </div>
                            </div>
                            <div className="space-y-2">
                                <Field label="Structured Tool Gateway" help={
                                            <>
                                                <strong>Structured Tool Gateway</strong> — runs a dedicated full-local tool-decision pass separate from spoken-response parsing.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Helps weaker LLMs reliably emit tool calls without polluting the spoken reply.</li>
                                                    <li>STT-only and TTS-only modular pipelines are unaffected.</li>
                                                </ul>
                                            </>
                                        }>
                                <div className="flex items-center gap-2 p-2 rounded border border-input bg-background">
                                    <TextInput
                                        type="checkbox"
                                        checked={Boolean(localProviderConfig.tool_gateway_enabled ?? true)}
                                        onChange={(e) => updateLocalProviderConfig('tool_gateway_enabled', e.target.checked)}
                                    />
                                    <span className="text-sm">Enable for full-local provider only</span>
                                </div>
                                </Field>
                                <p className="text-xs text-muted-foreground">
                                    Enables a dedicated full-local tool decision pass (separate from spoken response parsing).
                                </p>
                                <p className="text-xs text-muted-foreground">
                                    STT-only and TTS-only modular paths are not changed by this switch.
                                </p>
                            </div>
                        </div>

                        <div className="rounded-md border border-border bg-muted/20 p-3 text-xs space-y-1">
                            <div className="flex items-center justify-between gap-2">
                                <span className="text-muted-foreground">Local AI Server</span>
                                <span className={`font-mono ${localConnected && !unconfirmed && localAIState !== 'degraded' ? 'text-green-600' : 'text-yellow-600'}`}>
                                    {unconfirmed ? 'usage unconfirmed' : localConnected ? (localAIState === 'degraded' ? 'degraded' : 'connected') : 'not-connected'}
                                </span>
                            </div>
                            <div className="flex items-center justify-between gap-2">
                                <span className="text-muted-foreground">Capability</span>
                                <span className="font-mono">{toolCapabilityLevel || 'unknown'}</span>
                            </div>
                            <div className="flex items-center justify-between gap-2">
                                <span className="text-muted-foreground">Resolved policy</span>
                                <span className="font-mono">{resolvedToolPolicy}</span>
                            </div>
                        </div>

                        {policyMismatchWarning && (
                            <div className="text-xs rounded-md border border-yellow-500/40 bg-yellow-500/10 px-3 py-2 text-yellow-700 dark:text-yellow-300">
                                Current override may not match detected model capability. Use Auto unless you are intentionally forcing this mode.
                            </div>
                        )}
                    </div>
                </ConfigCard>
            </ConfigSection>
            </>}
            </fieldset>
        </div>
    );
};

// Agents → Defaults shows the fallback fields without the extra section heading (mock).
function DefaultsSection({ plain, children }: { plain: boolean; children: ReactNode }) {
    return plain ? <div className="space-y-4">{children}</div>
        : <ConfigSection title="Default Parameters" description="Fallback settings when not specified by an agent.">{children}</ConfigSection>;
}

export default LLMPage;
