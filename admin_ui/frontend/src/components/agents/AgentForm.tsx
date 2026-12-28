import {Toggle} from '../ui/Toggle';
import {AgentTextRoutes, useTextOwnership} from '../config/SetPerAgentNotice';
import { Field } from '@/components/ui/Field';
import React, { useState, useEffect, useMemo, useRef } from 'react';
import axios from 'axios';
import yaml from 'js-yaml';
import { useSearchParams } from 'react-router-dom';
import { SettingsPage } from '../shell/SettingsPage';
import {Button} from '../ui/Button';
import { SaveBar } from '../ui/SaveBar';
import { useSettingsForm, type SaveResult } from '../../hooks/useSettingsForm';
import { settingsSaveResult } from '../../hooks/settingsSaveResult';
import { TextInput } from '../ui/TextInput';
import { TextArea } from '../ui/TextArea';
import { Select } from '../ui/Select';
import { AgentAvatarPicker, type AgentAppearance } from './AgentAvatar';
import { FormInput, FormSelect, FormLabel } from '../ui/FormComponents';
import { getEffectiveFullAgentKind, isFullAgentProvider } from '../../utils/providerNaming';
import AgentToolPicker from './AgentToolPicker';
import {
    transferDestinationsFromConfig,
    inactivityFallbackDestinations,
    type TransferDestination,
} from './agentToolInventory';
import type { AgentResourceOption } from './ResourceAccessEditor';
import {
    ToolDef, AgentToolState, parseAgentConfig, serializeAgentConfig, validCallerLanguages, phaseOf, isToolChecked,
} from './agentToolConfig';
import { PromptToolHighlight } from '../ui/PromptToolHighlight';
import { notify } from '../ui/notify';
import { canonicalToolName, type ToolStatus } from '../../utils/promptTools';
import { voiceControlState, type ProviderVoiceMeta } from '../../utils/agentVoice';

export interface Agent {
    avatar_preset?: string | null;
    avatar_image?: string | null;
    greeting_owned_at?: string | null;
    prompt_owned_at?: string | null;
    slug: string;
    display_name: string;
    extension?: string;
    role_label?: string;
    provider: string;
    voice?: string;
    greeting?: string;
    prompt: string;
    audio_profile?: string;
    is_active: number;
    is_default: number;
    is_operator_managed: number;
    source_file?: string;
    tools_json?: string;
    mcp_json?: string;
    extra_json?: string;
    tool_configs_json?: string;
    hangup_policy_json?: string;
    notes?: string;
    email_recipient?: string;
    email_from?: string;
    email_enabled?: boolean | null;
}

interface AgentTemplate {
    id: string;
    display_name: string;
    prompt: string;
    greeting: string;
    role_label?: string;
}

interface AgentFormProps {
    actions?: React.ReactNode;
    isOpen: boolean;
    onClose: () => void;
    onSaved: (agent: Agent | undefined, receipt: SaveResult) => void;
    savedResult?: SaveResult;
    agent?: Agent | null;
    initialSection?: string;
}

const slugify = (name: string): string =>
    name.toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '');

function initialDraft(agent?: Agent | null) {
    return {
        displayName: agent?.display_name || '', slug: agent?.slug || '', voice: agent?.voice || '',
        audioProfile: agent?.audio_profile || '', extension: agent?.extension || '', roleLabel: agent?.role_label || '',
        greeting: agent?.greeting || '',
        builtinGreeting: Boolean(agent?.greeting_owned_at && !agent.greeting),
        builtinPrompt: Boolean(agent?.prompt_owned_at && !agent.prompt),
        prompt: agent?.prompt || '', notes: agent?.notes || '',
        isActive: agent?.is_active ?? 1, emailRecipient: agent?.email_recipient || '', emailFrom: agent?.email_from || '',
        emailEnabled: agent?.email_enabled == null ? '' : agent.email_enabled ? 'enabled' : 'disabled',
        appearance: {avatar_preset: agent?.avatar_preset || 'male', avatar_image: agent?.avatar_image || null} as AgentAppearance,
        toolState: parseAgentConfig(agent ?? null),
    };
}
type AgentDraft = ReturnType<typeof initialDraft>;

const AgentForm: React.FC<AgentFormProps> = ({ isOpen, onSaved, agent, initialSection = 'general', savedResult, actions }) => {
    const isNew = !agent;
    const [sectionParams, setSectionParams] = useSearchParams();
    const section = ['general', 'conversation', 'tools', 'advanced'].includes(
        sectionParams.get('tab') || ''
    )
        ? sectionParams.get('tab')!
        : initialSection;
    useEffect(() => {
        if ((!['general','conversation','tools','advanced'].includes(sectionParams.get('tab') || '') && (sectionParams.has('tab') || initialSection !== 'general'))) {
            const next = new URLSearchParams(sectionParams);
            next.set('tab', initialSection);
            setSectionParams(next, { replace: true });
        }
    }, [initialSection, sectionParams, setSectionParams]);
    const ownership = useTextOwnership(isOpen && !!agent && section === 'conversation');
    const [readingImage, setReadingImage] = useState(false);
    const [slugManuallyEdited, setSlugManuallyEdited] = useState(false);
    const original = useMemo(() => initialDraft(agent), [agent]);
    const accepted = useRef(original);
    const returned = useRef<Agent | undefined>(undefined);
    const form = useSettingsForm<AgentDraft>({
        initial: () => original,
        load: async () => original,
        save: persist,
        preparing: readingImage,
        canSave: () => isOpen && !readingImage,
        invalidate: ['agents', 'changes', 'home'],
    });
    const {saving} = form;
    // A create error is a click result: the shared toast and bell, never text in the header row.
    useEffect(() => { if (isNew && form.error instanceof Error) notify('error', form.error.message); }, [isNew, form.error]);
    const { displayName, slug, voice, audioProfile, extension, roleLabel, greeting, prompt, notes, isActive,
        emailRecipient, emailFrom, emailEnabled, appearance, toolState } = form.value ?? original;
    function setField<K extends keyof AgentDraft>(key: K, value: AgentDraft[K]) {
        form.setValue(previous => ({...previous,[key]:value,
            ...(key==='greeting' && value && {builtinGreeting:false}),
            ...(key==='prompt' && value && {builtinPrompt:false}),
        }));
    }
    function setToolState(change: React.SetStateAction<AgentToolState>) {
        form.setValue(previous=>({...previous,toolState:typeof change==='function'?change(previous.toolState):change}));
    }
    const notified = useRef<SaveResult | undefined>(undefined);
    useEffect(() => {
        if (form.lastResult && notified.current !== form.lastResult) {
            notified.current = form.lastResult;
            onSaved(returned.current, form.lastResult);
        }
    }, [form.lastResult, onSaved]);

    // Tool catalog (for the picker) + engine option sources.
    const [catalog, setCatalog] = useState<ToolDef[]>([]);
    const [catalogLoading, setCatalogLoading] = useState(true);
    const [catalogError, setCatalogError] = useState(false);
    const [disabledTools, setDisabledTools] = useState<Set<string>>(new Set());
    const [transferDestinations, setTransferDestinations] = useState<TransferDestination[]>([]);
    const [completionGlobalDefault, setCompletionGlobalDefault] = useState("hangup");
    const [fallbackTransferEnabled, setFallbackTransferEnabled] = useState(false);
    const [googleCalendars, setGoogleCalendars] = useState<AgentResourceOption[]>([]);
    const [microsoftAccounts, setMicrosoftAccounts] = useState<AgentResourceOption[]>([]);
    const [calendlyAppointments, setCalendlyAppointments] = useState<AgentResourceOption[]>([]);
    const [voicemailMailboxes, setVoicemailMailboxes] = useState<AgentResourceOption[]>([]);
    // Tool-reference highlighting for the prompt: detect every catalog tool name,
    // colour-code by in-call status for this agent.
    const knownToolNames = useMemo(() => catalog.map((t) => t.name), [catalog]);
    const toolStatusMap = useMemo(() => {
        // Accept legacy aliases (e.g. a stored 'transfer' → catalog 'blind_transfer').
        const inCallCanon = new Set([...toolState.inCallTools, ...toolState.inCallHttpTools].map(canonicalToolName));
        const map: Record<string, ToolStatus> = {};
        for (const t of catalog) {
            const checked = isToolChecked(toolState, t) || inCallCanon.has(t.name);
            map[t.name] = phaseOf(t) !== 'in_call'
                ? 'unavailable'
                : disabledTools.has(t.name)
                    ? 'unavailable'
                    : !checked
                        ? 'unavailable'
                        : t.is_global ? 'global' : 'context';
        }
        return map;
    }, [catalog, toolState, disabledTools]);
    const [providersRaw, setProvidersRaw] = useState<Record<string, unknown>>({});
    const [pipelinesRaw, setPipelinesRaw] = useState<Record<string, unknown>>({});
    const [availableProfiles, setAvailableProfiles] = useState<string[]>([]);
    const [voiceMeta, setVoiceMeta] = useState<ProviderVoiceMeta[] | null>(null);

    // Templates (create only)
    const [templates, setTemplates] = useState<AgentTemplate[]>([]);
    const [selectedTemplate, setSelectedTemplate] = useState('');


    useEffect(() => {
        if (!isOpen) return;
        loadConfig();
        loadCatalog();
        loadVoiceMeta();
        if (isNew) loadTemplates();
    }, [isOpen, isNew]);



    const loadConfig = async () => {
        setFallbackTransferEnabled(false);
        setTransferDestinations([]);
        setGoogleCalendars([]);
        setMicrosoftAccounts([]);
        setVoicemailMailboxes([]);
        try {
            const res = await axios.get('/api/config/yaml');
            if (res.data.yaml_error) return;
            const parsed = yaml.load(res.data.content) as Record<string, unknown>;
            if (!parsed) return;

            const providersBlock = (parsed.providers as Record<string, unknown>) || {};
            setProvidersRaw(providersBlock);
            setPipelinesRaw((parsed.pipelines as Record<string, unknown>) || {});

            const profilesBlock = (parsed.profiles as Record<string, unknown>) || {};
            const profileNames = Object.entries(profilesBlock)
                .filter(([k, v]) => k !== 'default' && !!v && typeof v === 'object' && !Array.isArray(v))
                .map(([k]) => k)
                .sort();
            setAvailableProfiles(profileNames);

            const toolsBlock = (parsed.tools as Record<string, unknown>) || {};
            setFallbackTransferEnabled((toolsBlock.transfer as Record<string, unknown> | undefined)?.enabled !== false);
            const transferBlock = (toolsBlock.transfer as Record<string, unknown>) || {};
            const hangupBlock = (toolsBlock.hangup_call as Record<string, unknown>) || {};
            const completion = (hangupBlock.completion as Record<string, unknown>) || {};
            setCompletionGlobalDefault(String(completion.default_next_step || 'hangup'));
            const completionKeys = Array.isArray(completion.destination_keys) ? completion.destination_keys : [];
            setTransferDestinations(transferDestinationsFromConfig(transferBlock.destinations).map(destination => ({
                ...destination, completionAllowed: hangupBlock.enabled !== false && transferBlock.enabled !== false && completionKeys.includes(destination.key),
            })));

            const asRecord = (value: unknown): Record<string, unknown> =>
                value && typeof value === 'object' && !Array.isArray(value)
                    ? value as Record<string, unknown> : {};
            const resourceOptions = (
                inventory: Record<string, unknown>,
                detailFields: string[],
            ): AgentResourceOption[] => Object.entries(inventory).map(([key, raw]) => {
                const item = asRecord(raw);
                const detail = detailFields
                    .map(field => String(item[field] || '').trim())
                    .filter(Boolean)
                    .join(' · ');
                return {
                    key,
                    label: String(item.name || item.label || key),
                    detail,
                };
            });

            const google = asRecord(toolsBlock.google_calendar);
            const googleInventory = asRecord(google.calendars);
            setGoogleCalendars(Object.keys(googleInventory).length
                ? resourceOptions(googleInventory, ['calendar_id', 'timezone'])
                : (google.calendar_id || google.credentials_path
                    ? [{ key: 'default', label: 'Default', detail: String(google.calendar_id || '') }]
                    : []));

            const microsoft = asRecord(toolsBlock.microsoft_calendar);
            setCalendlyAppointments(resourceOptions(asRecord(asRecord(toolsBlock.calendly_calendar).appointments), ['duration']));
            const microsoftInventory = asRecord(microsoft.accounts);
            setMicrosoftAccounts(Object.keys(microsoftInventory).length
                ? resourceOptions(microsoftInventory, ['user_principal_name', 'calendar_id', 'timezone'])
                : (microsoft.calendar_id || microsoft.user_principal_name || microsoft.token_cache_path
                    ? [{
                        key: 'default',
                        label: 'Default',
                        detail: String(microsoft.user_principal_name || microsoft.calendar_id || ''),
                    }]
                    : []));

            const voicemail = asRecord(toolsBlock.leave_voicemail);
            const mailboxInventory = asRecord(voicemail.mailboxes);
            setVoicemailMailboxes(Object.keys(mailboxInventory).length
                ? resourceOptions(mailboxInventory, ['extension'])
                : (voicemail.extension
                    ? [{ key: 'default', label: 'Default', detail: String(voicemail.extension) }]
                    : []));

            // Tools disabled in YAML (e.g. tools.google_calendar.enabled: false) are
            // rejected at runtime even if an agent lists them — mark them unavailable.
            const disabled = new Set<string>();
            const collectDisabled = (block: unknown) => {
                if (block && typeof block === 'object') {
                    for (const [name, cfg] of Object.entries(block as Record<string, unknown>)) {
                        if (cfg && typeof cfg === 'object' && (cfg as { enabled?: unknown }).enabled === false) {
                            disabled.add(canonicalToolName(name));
                        }
                    }
                }
            };
            collectDisabled(parsed.tools);
            collectDisabled((parsed as Record<string, unknown>).in_call_tools);
            setDisabledTools(disabled);
        } catch {
            // Non-blocking: dropdowns degrade gracefully to free-text
        }
    };

    const loadVoiceMeta = async () => {
        try {
            const res = await axios.get('/api/config/providers/meta');
            const providers = Array.isArray(res.data?.providers) ? res.data.providers : null;
            setVoiceMeta(providers);
        } catch {
            setVoiceMeta(null); // Voice control degrades to free text
        }
    };

    const loadCatalog = async () => {
        setCatalogLoading(true);
        try {
            const res = await axios.get('/api/tools/catalog');
            const tools = Array.isArray(res.data?.tools) ? res.data.tools : [];
            setCatalog(tools);
            setCatalogError(false);
        } catch {
            setCatalog([]);
            setCatalogError(true);
        } finally {
            setCatalogLoading(false);
        }
    };

    const loadTemplates = async () => {
        try {
            const res = await axios.get('/api/agents/templates');
            setTemplates(Array.isArray(res.data) ? res.data : []);
        } catch {
            setTemplates([]);
        }
    };

    const handleDisplayNameChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        const val = e.target.value;
        setField('displayName', val);
        if (!slugManuallyEdited) {
            setField('slug', slugify(val));
        }
    };

    const handleSlugChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        setField('slug', e.target.value);
        setSlugManuallyEdited(true);
    };

    const handleTemplateSelect = (e: React.ChangeEvent<HTMLSelectElement>) => {
        const id = e.target.value;
        setSelectedTemplate(id);
        if (!id) return;
        const tpl = templates.find((t) => t.id === id);
        if (!tpl) return;
        setField('prompt', tpl.prompt);
        setField('greeting', tpl.greeting);
        if (tpl.role_label) setField('roleLabel', tpl.role_label);
    };

    async function persist(draft: AgentDraft): Promise<SaveResult> {
        if (!draft.displayName.trim()) throw new Error('Display name is required');
        if (isNew && !draft.slug.trim()) throw new Error('Slug is required');
        if (!draft.toolState.provider && !draft.toolState.pipeline) throw new Error('Choose a provider or pipeline');
        if (draft.toolState.hangupMarkerStrategy !== 'inherit' && !draft.toolState.hangupEndCallMarkers.some(marker=>marker.trim())) {
            throw new Error('Add at least one end-call marker or select Inherit global');
        }
        const languages = draft.toolState.inputLanguageCodes;
        if ((isNew || languages !== accepted.current.toolState.inputLanguageCodes) && !validCallerLanguages(languages)) {
            throw new Error('Enter up to 250 comma-separated caller languages such as uk-UA, ru-RU or leave the field blank.');
        }
        const payload = buildPayload(draft);
        const previous = buildPayload(accepted.current);
        const changed = Object.fromEntries(Object.entries(payload).filter(([key,value]) => JSON.stringify(value)!==JSON.stringify(previous[key])));
        const fallbackChanged = isNew || 'extra_json' in changed || 'tool_configs_json' in changed;
        const noInput = (key: string): string => typeof draft.toolState.noInput[key] === 'string' ? draft.toolState.noInput[key] as string : '';
        const timeoutAction = noInput('timeout_action') || 'hangup';
        if (fallbackChanged && !['hangup', 'transfer'].includes(timeoutAction)) {
            throw new Error('Choose a supported inbound timeout action');
        }
        const scopedFallbacks = inactivityFallbackDestinations(
            transferDestinations, draft.toolState.transferDestinationPolicy, draft.toolState.transferDestinationKeys,
        );
        if (fallbackChanged && timeoutAction === 'transfer' && (!fallbackTransferEnabled || !scopedFallbacks.some(
            destination => destination.key === noInput('fallback_destination'),
        ))) {
            throw new Error('Choose an available fallback destination within this Agent’s transfer scope');
        }
        if (fallbackChanged && noInput('transfer_message').trim().length > 500) {
            throw new Error('Keep the transfer message within 500 characters');
        }
        try {
            const textModes: Record<string,'builtin'|'inherit'> = {};
            for (const [field,flag] of [['greeting','builtinGreeting'],['prompt','builtinPrompt']] as const) {
                if (!draft[field].trim() && (draft[flag] !== accepted.current[flag] || (!isNew && accepted.current[field].trim()))) {
                    textModes[field] = draft[flag] ? 'builtin' : 'inherit';
                }
            }
            const intent = Object.keys(textModes).length ? {text_modes:textModes} : {};
            Object.assign(changed,intent);
            const response = isNew
                ? await axios.post('/api/agents', {...payload, ...intent, slug: draft.slug.trim()})
                : Object.keys(changed).length
                    ? await axios.patch(`/api/agents/${encodeURIComponent(agent!.slug)}`, changed)
                    : undefined;
            accepted.current=draft;
            returned.current=response?.data;
            return settingsSaveResult(response?.data ?? {});
        } catch (error) {
            const detail = (error as {response?:{data?:{detail?:unknown}}}).response?.data?.detail;
            throw new Error(typeof detail==='string'?detail:'Save failed. Check the selected image and settings, then try again.');
        }
    }

    const engineOptions = [
        { value: '', label: '— select provider or pipeline —' },
        ...Object.keys(pipelinesRaw).sort().map((name) => ({
            value: `pipeline:${name}`, label: `[Pipeline] ${name}`,
        })),
        ...Object.entries(providersRaw)
            .sort(([a], [b]) => a.localeCompare(b))
            .filter(([name, p]) => isFullAgentProvider(p, name))
            .filter(([name, p]) => (p as Record<string, unknown>).enabled !== false || toolState.provider === name)
            .map(([name]) => ({ value: `provider:${name}`, label: `[Provider] ${name}` })),
    ];

    const engineValue = toolState.pipeline
        ? `pipeline:${toolState.pipeline}`
        : (toolState.provider ? `provider:${toolState.provider}` : '');

    const handleEngineChange = (raw: string) => {
        if (!raw) setToolState((s) => ({ ...s, provider: '', pipeline: '' }));
        else if (raw.startsWith('pipeline:')) setToolState((s) => ({ ...s, pipeline: raw.slice('pipeline:'.length), provider: '' }));
        else if (raw.startsWith('provider:')) setToolState((s) => ({ ...s, provider: raw.slice('provider:'.length), pipeline: '' }));
    };

    const updateNoInputOverride = (key: string, value: unknown) => {
        setToolState((state) => {
            const next = { ...state.noInput };
            if (value === '' || value === undefined) delete next[key];
            else next[key] = value;
            return { ...state, noInput: next };
        });
    };

    const updateNoInputNumberOverride = (
        key: 'initial_timeout_sec' | 'grace_timeout_sec' | 'max_check_ins',
        raw: string,
        minimum: number,
        maximum: number,
        integerOnly = false,
    ) => {
        if (raw === '') {
            updateNoInputOverride(key, '');
            return;
        }
        const value = Number(raw);
        if (!Number.isFinite(value) || value < minimum || value > maximum || (integerOnly && !Number.isInteger(value))) {
            return;
        }
        updateNoInputOverride(key, value);
    };

    const noInputNumber = (key: string): number | '' =>
        typeof toolState.noInput[key] === 'number' ? (toolState.noInput[key] as number) : '';

    const noInputString = (key: string): string =>
        typeof toolState.noInput[key] === 'string' ? (toolState.noInput[key] as string) : '';
    const fallbackDestinations = inactivityFallbackDestinations(
        transferDestinations, toolState.transferDestinationPolicy, toolState.transferDestinationKeys,
    );

    const selectedProvider = providersRaw[toolState.provider] as Record<string, unknown> | undefined;
    const providerKind = toolState.pipeline ? null : getEffectiveFullAgentKind(selectedProvider, toolState.provider);
    const repairLanguages = !validCallerLanguages(original.toolState.inputLanguageCodes);
    const languageHintsInactive = selectedProvider?.use_vertex_ai === true || selectedProvider?.enable_input_transcription === false;

    const profileOptions = [
        { value: '', label: '— default —' },
        ...availableProfiles.map((p) => ({ value: p, label: p })),
    ];

    const templateOptions = [
        { value: '', label: '— choose a template (optional) —' },
        ...templates.map((t) => ({ value: t.id, label: t.display_name })),
    ];

    const buildPayload = (draft: AgentDraft): Record<string, unknown> => {
        const {displayName,voice,audioProfile,extension,roleLabel,greeting,prompt,notes,isActive,emailRecipient,emailFrom,emailEnabled,appearance,toolState}=draft;
        const engineValue = toolState.pipeline ? 'pipeline:'+toolState.pipeline : toolState.provider ? 'provider:'+toolState.provider : '';
        const cfg = serializeAgentConfig(toolState);
        const original = parseAgentConfig(agent);
        const engineChanged = cfg.provider !== original.provider || toolState.pipeline !== original.pipeline;
        const vc = voiceControlState(voiceMeta, engineValue, voice);
        // An appearance-only save must never clear an existing provider voice.
        const effectiveVoice = (isNew || engineChanged) && vc.control === 'disabled' ? null : (voice || null);
        return {
            display_name: displayName.trim(),
            provider: cfg.provider,
            voice: effectiveVoice,
            avatar_preset: appearance.avatar_preset || 'male',
            avatar_image: appearance.avatar_image || null,
            audio_profile: audioProfile || null,
            extension: extension || null,
            role_label: roleLabel || null,
            greeting: greeting || '',
            prompt: prompt || '',
            notes: notes || null,
            tools_json: cfg.tools_json,
            mcp_json: cfg.mcp_json,
            extra_json: cfg.extra_json,
            tool_configs_json: cfg.tool_configs_json,
            hangup_policy_json: cfg.hangup_policy_json,
            email_recipient: emailRecipient || null,
            email_from: emailFrom || null,
            // Tri-state: '' means inherit — send explicit null (PATCH clears the column),
            // never false. 'enabled' -> true, 'disabled' -> false.
            email_enabled: emailEnabled === '' ? null : emailEnabled === 'enabled',
            ...(!isNew ? { is_active: isActive } : {}),
        };
    };
    const sections = [
        { id: 'general', label: 'General', description: 'Identity, appearance and voice' },
        { id: 'conversation', label: 'Conversation', description: 'Greeting and instructions' },
        { id: 'tools', label: 'Tools', description: 'Capabilities and access' },
        { id: 'advanced', label: 'Advanced', description: 'Call behavior and overrides' },
    ];

    if (!isOpen) return null;
    return (
        <div className="max-w-6xl space-y-6 pb-6">
            <SettingsPage
                back={{ to: '/agents', label: 'Back to agents' }}
                eyebrow="Agent settings"
                name={isNew ? 'Create an agent' : agent?.display_name}
                pills={
                    !isNew && (
                        <>
                            {agent?.is_default === 1 && (
                                <span className="rounded bg-primary/10 px-2 py-1 text-xs text-primary">
                                    Default
                                </span>
                            )}
                            <span className="rounded bg-secondary px-2 py-1 text-xs">
                                {agent?.is_active === 1 ? 'Enabled' : 'Disabled'}
                            </span>
                        </>
                    )
                }
                onSave={() => void form.save()}
                savedResult={isNew ? form.lastResult : undefined}
                saving={saving || readingImage}
                tabs={sections}
                actions={
                    isNew ? (
                        <div className="flex flex-wrap items-center gap-2">
                            <Button
                                loading={saving || readingImage}
                                onClick={() => void form.save()}
                            >
                                Create agent
                            </Button>
                        </div>
                    ) : (
                        <div className="flex flex-wrap items-center gap-2">
                            {actions}
                            <SaveBar
                                dirty={form.dirty}
                                saving={saving || readingImage}
                                error={form.error}
                                applyHint="Applies to new calls"
                                lastResult={form.lastResult ?? savedResult}
                                onSave={() => {
                                    void form.save();
                                }}
                                onReset={() => {
                                    form.reset();
                                    setSlugManuallyEdited(false);
                                    setSelectedTemplate('');
                                }}
                            />
                        </div>
                    )
                }
            >
            <fieldset disabled={saving} className="min-w-0 rounded-xl border border-border bg-card p-4 sm:p-6 space-y-6 disabled:opacity-70">
                <div><h2 className="text-lg font-semibold">{sections.find(item => item.id === section)?.label}</h2>
                    <p className="mt-1 text-sm text-muted-foreground">{sections.find(item => item.id === section)?.description}</p></div>
                <section hidden={section !== 'general'} className="space-y-5" aria-label="General settings">
                    <AgentAvatarPicker value={appearance} onChange={value=>setField('appearance',value)} onBusyChange={setReadingImage} />
                {/* Template picker — create only */}
                {isNew && templates.length > 0 && (
                    <FormSelect
                        id="agent-template"
                        label="Start from template"
                        options={templateOptions}
                        value={selectedTemplate}
                        onChange={handleTemplateSelect}
                    />
                )}

                <FormInput
                    id="agent-display-name"
                    label="Display Name"
                    value={displayName}
                    onChange={handleDisplayNameChange}
                    placeholder="e.g. Receptionist"
                    required
                />

                {isNew && (
                    <Field className="mb-4" htmlFor="agent-slug" label="Slug" help="Unique identifier used in dialplan and API. Auto-generated from display name; cannot be changed after creation.">
                        <TextInput
                            id="agent-slug"
                            value={slug}
                            onChange={handleSlugChange}
                            placeholder="e.g. receptionist"
                            className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                        />
                        <p className="text-xs text-muted-foreground mt-1">Lowercase letters, digits, and underscores only.</p>
                    </Field>
                )}

                <FormSelect
                    id="agent-engine"
                    label="Provider or pipeline"
                    options={engineOptions}
                    value={engineValue}
                    onChange={(e) => handleEngineChange(e.target.value)}
                    tooltip="Choose a monolithic provider or a modular pipeline. They are mutually exclusive — picking one clears the other."
                />

                {(() => {
                    const vc = voiceControlState(voiceMeta, engineValue, voice);
                    const inputClass = "flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring";
                    return (
                        <Field className="mb-4" htmlFor="agent-voice" label={toolState.provider && vc.control !== 'disabled' ? `Voice for ${toolState.provider}` : 'Voice'} help="Choose a voice for the selected provider or pipeline. Leave empty to use its default. When a call is routed to Grok, a voice recognized as belonging to another provider falls back to the Grok instance’s default.">
                            {vc.control === 'select' && (
                                <Select
                                    id="agent-voice"
                                    value={voice}
                                    onChange={(e) => setField('voice', e.target.value)}
                                    className={inputClass}
                                >
                                    {vc.options.map((o) => (
                                        <option key={o.id || '__default'} value={o.id}>{o.label}</option>
                                    ))}
                                </Select>
                            )}
                            {vc.control === 'combo' && (
                                <>
                                    <TextInput
                                        id="agent-voice"
                                        value={voice}
                                        onChange={(e) => setField('voice', e.target.value)}
                                        placeholder="— provider default —"
                                        list="agent-voice-options"
                                        className={inputClass}
                                    />
                                    <datalist id="agent-voice-options">
                                        {vc.options.map((o) => (
                                            <option key={o.id} value={o.id}>{o.label}</option>
                                        ))}
                                    </datalist>
                                </>
                            )}
                            {vc.control === 'disabled' && (
                                <TextInput
                                    id="agent-voice"
                                    value=""
                                    disabled
                                    placeholder={vc.note}
                                    className={`${inputClass} opacity-60 cursor-not-allowed`}
                                />
                            )}
                            {vc.control !== 'disabled' && vc.note && (
                                <p className="text-xs text-muted-foreground mt-1">{vc.note}</p>
                            )}
                            {vc.unrecognized && (
                                <p className="text-xs text-amber-600 dark:text-amber-500 mt-1">
                                    {vc.unrecognizedFailsClosed
                                        ? 'This saved Deepgram voice is not in the supported Deepgram catalog. It is preserved for review, but calls will fail until you select a supported voice or clear the override after confirming the provider default matches.'
                                        : 'This voice is not in the provider catalog — calls will fall back to its default voice until you pick a valid one.'}
                                </p>
                            )}
                            {vc.familyMismatch && <p className="text-xs text-red-600 dark:text-red-500 mt-1" role="alert">This saved voice does not match the provider TTS API version (Aura v1 or Flux v2). It is preserved for review, but calls will fail until you select a matching voice or clear the override.</p>}
                            {vc.languageMismatch && (
                                <p
                                    className="text-xs text-red-600 dark:text-red-500 mt-1"
                                    role="alert"
                                >
                                    This saved Deepgram voice does not match the provider Agent
                                    Language ({vc.requiredLanguage}). It is preserved for review,
                                    but calls will fail until you select a matching voice or clear
                                    the override after confirming the provider default matches.
                                </p>
                            )}
                        </Field>
                    );
                })()}

                {(providerKind === 'google_live' || repairLanguages || !validCallerLanguages(toolState.inputLanguageCodes)) && (
                    <Field className="mb-4" htmlFor="agent-caller-languages" label="Caller languages"
                        help="Google Live uses these BCP-47 hints for caller transcription only. Separate languages with commas. Leave blank for automatic detection.">
                        <TextInput
                            id="agent-caller-languages"
                            placeholder="uk-UA, ru-RU"
                            value={toolState.inputLanguageCodes}
                            onChange={(e) => setToolState((s) => ({ ...s, inputLanguageCodes: e.target.value }))}
                        />
                        <p className="mt-1 text-xs text-muted-foreground">
                            {providerKind !== 'google_live' || languageHintsInactive
                                ? 'Inactive here. Saved hints apply only to Google Live Developer API with input transcription enabled.'
                                : 'Optional. Use language tags such as uk-UA, zh-Hant-TW or es-419. Leave blank for automatic detection.'}
                        </p>
                    </Field>
                )}

                <FormSelect
                    id="agent-audio-profile"
                    label="Audio Profile"
                    options={profileOptions}
                    value={audioProfile}
                    onChange={(e) => setField('audioProfile', e.target.value)}
                    tooltip="Audio codec/transport profile. Leave blank to use the system default."
                />

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <FormInput
                        id="agent-extension"
                        label="Extension"
                        value={extension}
                        onChange={(e) => setField('extension', e.target.value)}
                        placeholder="e.g. 100"
                        tooltip="Dialplan extension that routes to this agent (informational)."
                    />
                    <FormInput
                        id="agent-role-label"
                        label="Role Label"
                        value={roleLabel}
                        onChange={(e) => setField('roleLabel', e.target.value)}
                        placeholder="e.g. Receptionist"
                        tooltip="Human-readable role shown on the card."
                    />
                </div>

                <div className="mb-4">
                    <Field label="Notes" htmlFor="agent-notes" help="Internal notes about this agent — not used at runtime.">
                        <TextArea
                            id="agent-notes"
                            value={notes}
                            onChange={(e) => setField('notes', e.target.value)}
                            rows={3}
                            placeholder="Internal notes about this agent…"
                            className="flex w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring resize-y"
                        />
                    </Field>
                </div>

                {!isNew && (
                    <Field htmlFor="agent-active" label="Active" help="Inactive agents are excluded from call routing. Changes apply to new calls after saving." className="mb-4 p-3 border border-border rounded-lg bg-card/50">
                        <div>
                            <p className="text-xs text-muted-foreground">Inactive agents are excluded from call routing.</p>
                        </div>
                        <span className="relative inline-flex items-center cursor-pointer">
                            <TextInput
                                id="agent-active"
                                type="checkbox"
                                aria-label="Agent active"
                                className="absolute inset-0 z-10 h-full w-full cursor-pointer opacity-0 peer"
                                checked={isActive === 1}
                                onChange={(e) => setField('isActive', e.target.checked ? 1 : 0)}
                            />
                            <div className="w-9 h-5 bg-muted peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-ring rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-background after:border-border after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-primary"></div>
                        </span>
                    </Field>
                )}


                </section>
                <section hidden={section !== 'conversation'} className="space-y-5" aria-label="Conversation settings">
                <div className="mb-4">
                    <FormLabel htmlFor="agent-greeting" tooltip="First words the agent speaks when a call connects. Use {caller_name} for the caller's name.">
                        Greeting
                    </FormLabel>
                    <p className="text-xs text-muted-foreground">This text is visible in configuration. Keep credentials in dedicated credential fields.</p>
                    <TextInput
                        id="agent-greeting"
                        value={greeting}
                        onChange={(e) => setField('greeting', e.target.value)}
                        placeholder="Hi, how can I help you today?"
                        className="flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                    />
                    {!greeting.trim() && <div className="space-y-1">
                        <Field label="Use the built-in greeting" help="Use AVA's built-in greeting instead of inheriting it from the selected call route." className="flex items-center gap-2 text-sm"><Toggle role="checkbox"
                            checked={(form.value ?? original).builtinGreeting}
                            onChange={e=>setField('builtinGreeting',e.target.checked)}/></Field>
                        <p className="text-xs text-muted-foreground">Leave unchecked to inherit the greeting from the selected call route.</p>
                    </div>}
                    {agent && <AgentTextRoutes slug={agent.slug} field="greeting" report={ownership.error ? undefined : ownership.data} adopt={value=>setField('greeting',value)}/>}
                </div>

                <Field htmlFor="agent-connection-audio-enabled" label="Play ringback while connecting" help="Plays caller-only audio after answer while the selected provider or pipeline initializes, then stops it when the greeting audio is ready. It is not sent to the AI audio leg." className="mb-4 border border-border rounded-lg bg-card/50 p-3">
                    <div className="flex items-center justify-between gap-4">
                        <div>
                            <p className="text-xs text-muted-foreground mt-1">
                                Avoids silent wait time during provider and pipeline startup.
                            </p>
                        </div>
                        <span className="relative inline-flex items-center cursor-pointer">
                            <TextInput
                                id="agent-connection-audio-enabled"
                                type="checkbox"
                                className="absolute inset-0 z-10 h-full w-full cursor-pointer opacity-0 peer"
                                checked={Boolean(toolState.connectionAudio)}
                                onChange={(e) => setToolState((s) => ({
                                    ...s,
                                    connectionAudio: e.target.checked ? (s.connectionAudio || 'tone:ring') : '',
                                }))}
                            />
                            <div className="w-9 h-5 bg-muted peer-focus:outline-none peer-focus:ring-2 peer-focus:ring-ring rounded-full peer peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-background after:border-border after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-primary"></div>
                        </span>
                    </div>
                    {toolState.connectionAudio && (
                        <div className="mt-3">
                            <FormInput
                                id="agent-connection-audio-uri"
                                label="Connection audio URI"
                                value={toolState.connectionAudio}
                                onChange={(e) => setToolState((s) => ({ ...s, connectionAudio: e.target.value }))}
                                placeholder="tone:ring"
                                tooltip="Asterisk ARI media URI. tone:ring repeats until the greeting starts. You can also use a local sound such as sound:custom/please-wait or add a tone zone, for example tone:ring;tonezone=fr."
                            />
                        </div>
                    )}
                </Field>

                <div className="mb-4">
                    <FormLabel htmlFor="agent-prompt" tooltip="System prompt passed to the LLM. Use {company} as a placeholder for the business name.">
                        Prompt
                    </FormLabel>
                    <p className="text-xs text-muted-foreground">This text is visible in configuration. Keep credentials in dedicated credential fields.</p>
                    <PromptToolHighlight
                        id="agent-prompt"
                        value={prompt}
                        onChange={value=>setField('prompt',value)}
                        knownNames={knownToolNames}
                        statusMap={toolStatusMap}
                        rows={6}
                        placeholder="You are a helpful voice assistant…"
                    />
                    {!prompt.trim() && <div className="space-y-1">
                        <Field label="Use the built-in prompt" help="Use AVA's built-in prompt instead of inheriting it from the selected call route." className="flex items-center gap-2 text-sm"><Toggle role="checkbox"
                            checked={(form.value ?? original).builtinPrompt}
                            onChange={e=>setField('builtinPrompt',e.target.checked)}/></Field>
                        <p className="text-xs text-muted-foreground">Leave unchecked to inherit the prompt from the selected call route.</p>
                    </div>}
                    {agent && <AgentTextRoutes slug={agent.slug} field="prompt" report={ownership.error ? undefined : ownership.data} adopt={value=>setField('prompt',value)}/>}
                </div>


                </section>
                <section hidden={section !== 'tools'} className="space-y-5" aria-label="Tool settings">
                {catalogLoading ? <div role="status" aria-label="Loading tools" className="rounded-lg border border-border bg-muted/20 p-4 text-sm text-muted-foreground">
                    Loading tools and selections…
                </div> : <AgentToolPicker
                    catalog={catalog}
                    catalogError={catalogError}
                    state={toolState}
                    providerKind={providerKind}
                    hasLocalPrompt={Boolean(prompt.trim())}
                    onChange={setToolState}
                    transferDestinations={transferDestinations}
                    completionGlobalDefault={completionGlobalDefault}
                    googleCalendars={googleCalendars}
                    microsoftAccounts={microsoftAccounts}
                    calendlyAppointments={calendlyAppointments}
                    voicemailMailboxes={voicemailMailboxes}
                />}


                </section>
                <section hidden={section !== 'advanced'} className="space-y-5" aria-label="Advanced settings">
                <details
                    className="mb-4 border border-border rounded-lg bg-card/50"
                >
                    <summary className="cursor-pointer px-3 py-3 text-sm font-medium">
                        Caller Inactivity Overrides
                    </summary>
                    <div className="px-3 pb-3 pt-1 space-y-4 border-t border-border">
                        <p className="text-xs text-muted-foreground">
                            Inbound calls inherit the global 30-second watchdog. Outbound calls stay disabled until this agent explicitly opts in.
                        </p>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <FormSelect
                                id="agent-no-input-enabled"
                                label="Watchdog"
                                options={[
                                    { value: '', label: 'Inherit global setting' },
                                    { value: 'enabled', label: 'Enabled for this agent' },
                                    { value: 'disabled', label: 'Disabled for this agent' },
                                ]}
                                value={toolState.noInput.enabled === true ? 'enabled' : toolState.noInput.enabled === false ? 'disabled' : ''}
                                onChange={(e) => updateNoInputOverride('enabled', e.target.value === '' ? '' : e.target.value === 'enabled')}
                                tooltip="Overrides the global caller inactivity policy for this agent."
                            />
                            <FormSelect
                                id="agent-no-input-outbound"
                                label="Outbound Calls"
                                options={[
                                    { value: 'disabled', label: 'Disabled (default)' },
                                    { value: 'enabled', label: 'Enable for this agent' },
                                ]}
                                value={toolState.noInput.outbound_enabled === true ? 'enabled' : 'disabled'}
                                onChange={(e) => updateNoInputOverride('outbound_enabled', e.target.value === 'enabled' ? true : '')}
                                tooltip="Outbound campaigns never inherit this globally. This agent must explicitly enable the watchdog."
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                            <FormInput
                                id="agent-no-input-initial"
                                label="Initial Silence (sec)"
                                type="number"
                                min="1"
                                max="3600"
                                value={noInputNumber('initial_timeout_sec')}
                                placeholder="Inherit: 30"
                                onChange={(e) => updateNoInputNumberOverride('initial_timeout_sec', e.target.value, 1, 3600)}
                            />
                            <FormInput
                                id="agent-no-input-grace"
                                label="Reply Grace (sec)"
                                type="number"
                                min="1"
                                max="3600"
                                value={noInputNumber('grace_timeout_sec')}
                                placeholder="Inherit: 15"
                                onChange={(e) => updateNoInputNumberOverride('grace_timeout_sec', e.target.value, 1, 3600)}
                            />
                            <FormInput
                                id="agent-no-input-attempts"
                                label="Check-In Attempts"
                                type="number"
                                min="0"
                                max="10"
                                step="1"
                                value={noInputNumber('max_check_ins')}
                                placeholder="Inherit: 1"
                                onChange={(e) => updateNoInputNumberOverride('max_check_ins', e.target.value, 0, 10, true)}
                            />
                        </div>

                        <FormInput
                            id="agent-no-input-check-in"
                            label="Check-In Message"
                            value={noInputString('check_in_message')}
                            placeholder="Inherit: Are you still there?"
                            onChange={(e) => updateNoInputOverride('check_in_message', e.target.value)}
                            tooltip="Spoken through the selected provider or pipeline in this agent's configured voice."
                        />
                        <FormSelect
                            id="agent-no-input-action"
                            label="Inbound timeout action"
                            value={noInputString('timeout_action') || 'hangup'}
                            options={[
                                { value: 'hangup', label: 'Hang up (default)' },
                                { value: 'transfer', label: 'Transfer to destination' },
                                ...(!['', 'hangup', 'transfer'].includes(noInputString('timeout_action'))
                                    ? [{ value: noInputString('timeout_action'), label: 'Unsupported saved action — choose an option' }] : []),
                            ]}
                            onChange={e => updateNoInputOverride('timeout_action', e.target.value)}
                            tooltip="Runs after the check-ins and reply grace are exhausted. Applies to inbound calls only; outbound inactivity behavior is unchanged. Saved changes apply to new calls."
                        />
                        {noInputString('timeout_action') === 'transfer' ? <>
                            <FormSelect
                                id="agent-no-input-destination"
                                label="Fallback destination"
                                value={noInputString('fallback_destination')}
                                options={[
                                    { value: '', label: 'Choose a destination' },
                                    ...fallbackDestinations.map(destination => ({ value: destination.key,
                                        label: `${destination.description || destination.key} (${destination.type}: ${destination.target})` })),
                                    ...(noInputString('fallback_destination') && !fallbackDestinations.some(d => d.key === noInputString('fallback_destination'))
                                        ? [{ value: noInputString('fallback_destination'), label: `${noInputString('fallback_destination')} (unavailable or outside scope)` }] : []),
                                ]}
                                onChange={e => updateNoInputOverride('fallback_destination', e.target.value)}
                                tooltip="Choose a configured extension, queue or ring group permitted by this Agent’s transfer destination policy. Configure destinations in Tools. This does not enable AI-invoked transfers."
                            />
                            {!fallbackTransferEnabled && <p role="alert" className="text-sm text-destructive">Enable the transfer service in Tools before saving a fallback.</p>}
                            <FormInput
                                id="agent-no-input-transfer-message"
                                label="Transfer message"
                                value={noInputString('transfer_message')}
                                placeholder="I still can't hear you. I'll transfer your call now."
                                onChange={e => updateNoInputOverride('transfer_message', e.target.value)}
                                tooltip="Spoken before the inbound fallback transfer. Leave blank for the default. A rejected or unavailable destination ends the call; an uncertain handoff is protected from an automatic hangup."
                            />
                        </> : <FormInput
                            id="agent-no-input-final"
                            label="Final Message"
                            value={noInputString('final_message')}
                            placeholder="Inherit global final message"
                            onChange={(e) => updateNoInputOverride('final_message', e.target.value)}
                            tooltip="Spoken immediately before the engine ends an inactive call."
                        />}
                    </div>
                </details>

                <div className="mb-2">
                    <FormInput
                        id="agent-background-music"
                        label="Background Music"
                        value={toolState.backgroundMusic}
                        onChange={(e) => setToolState((s) => ({ ...s, backgroundMusic: e.target.value }))}
                        placeholder="e.g. jingle"
                        tooltip="Asterisk music-on-hold class to play during the call. Leave blank for none."
                    />
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <FormInput
                        id="agent-email-recipient"
                        label="Email Recipient"
                        value={emailRecipient}
                        onChange={(e) => setField('emailRecipient', e.target.value)}
                        placeholder="e.g. ops@example.com"
                        tooltip="Email address that receives this agent's call summaries. Overrides the inherited recipient. Leave blank to inherit."
                    />
                    <FormInput
                        id="agent-email-from"
                        label="Email From Address"
                        value={emailFrom}
                        onChange={(e) => setField('emailFrom', e.target.value)}
                        placeholder="e.g. ava@example.com"
                        tooltip="From address for this agent's call-summary emails. Leave blank to inherit the inherited setting."
                    />
                </div>

                <FormSelect
                    id="agent-email-enabled"
                    label="Email Summaries"
                    options={[
                        { value: '', label: 'Inherit' },
                        { value: 'enabled', label: 'Enabled' },
                        { value: 'disabled', label: 'Disabled' },
                    ]}
                    value={emailEnabled}
                    onChange={(e) => setField('emailEnabled', e.target.value)}
                    tooltip="Whether this agent sends call-summary emails. 'Inherit' uses the inherited setting; 'Enabled'/'Disabled' override it for this agent."
                />

                <details className="mt-4 border border-border rounded-lg bg-card/50">
                    <summary className="cursor-pointer px-3 py-3 text-sm font-medium">
                        Hangup Guardrail Markers
                    </summary>
                    <div className="px-3 pb-3 pt-3 space-y-3 border-t border-border">
                        <p className="text-xs text-muted-foreground">
                            Configure end-call phrases for this Agent. The effective list is captured
                            when a new call starts and is sent to Full Local as call-scoped state.
                        </p>
                        <FormSelect
                            id="agent-hangup-marker-strategy"
                            label="Marker Policy"
                            options={[
                                { value: 'inherit', label: 'Inherit global markers' },
                                { value: 'extend', label: 'Extend global markers' },
                                { value: 'replace', label: 'Replace global markers' },
                            ]}
                            value={toolState.hangupMarkerStrategy}
                            onChange={(e) => setToolState((state) => ({
                                ...state,
                                hangupMarkerStrategy: e.target.value as AgentToolState['hangupMarkerStrategy'],
                                hangupEndCallMarkers: e.target.value === 'inherit'
                                    ? [] : state.hangupEndCallMarkers,
                            }))}
                            tooltip="Inherit keeps the global list. Extend adds Agent-specific phrases. Replace makes this Agent's list authoritative."
                        />
                        {toolState.hangupMarkerStrategy !== 'inherit' && (
                            <div>
                                <Field label="End-Call Markers" htmlFor="agent-hangup-end-call-markers" help="One literal phrase per line. Matching is case-insensitive.">
                                    <TextArea
                                        id="agent-hangup-end-call-markers"
                                        value={toolState.hangupEndCallMarkers.join('\n')}
                                        onChange={(e) => setToolState((state) => ({
                                            ...state,
                                            hangupEndCallMarkers: e.target.value.split('\n'),
                                        }))}
                                        rows={6}
                                        placeholder={'да\nнет\nдо свидания'}
                                        className="flex w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring resize-y"
                                    />
                                </Field>
                                {toolState.hangupEndCallMarkers.some((marker) =>
                                    marker.trim() && marker.trim().split(/\s+/).length === 1
                                ) && (
                                    <p className="mt-2 text-xs text-amber-600 dark:text-amber-400">
                                        Single-word markers such as “yes”, “no”, “да”, or “нет” are broad.
                                        Use them only for Agents whose workflow treats that answer as terminal.
                                    </p>
                                )}
                            </div>
                        )}
                    </div>
                </details>

                </section>
            </fieldset>
            </SettingsPage>
        </div>
    );
};

export default AgentForm;
