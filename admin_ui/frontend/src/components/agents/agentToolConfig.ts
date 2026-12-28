import type { ResourcePolicy } from './ResourceAccessEditor';

export interface ToolDef {
    name: string;
    description?: string;
    phase?: string;     // 'pre_call' | 'in_call' | 'post_call'
    source?: string;    // 'builtin' | 'http' | 'mcp' | 'a2a'
    is_global?: boolean;
}

export interface AgentToolState {
    provider: string;                 // '' when a pipeline is selected
    pipeline: string;                 // '' when a provider is selected
    inCallTools: string[];            // tools_json (builtin + mcp in-call names)
    inCallHttpTools: string[];        // extra.in_call_http_tools when it is a LIST
    inCallHttpToolsIsObject: boolean; // true when extra.in_call_http_tools is an inline-config OBJECT
    preCallTools: string[];           // extra.pre_call_tools
    postCallTools: string[];          // extra.post_call_tools
    disableGlobalPreCall: string[];   // extra.disable_global_pre_call_tools
    disableGlobalInCall: string[];    // extra.disable_global_in_call_tools
    disableGlobalPostCall: string[];  // extra.disable_global_post_call_tools
    backgroundMusic: string;          // extra.background_music
    inputLanguageCodes: string;       // editable comma-separated draft
    connectionAudio: string;          // extra.connection_audio (Asterisk media URI)
    noInput: Record<string, unknown>; // extra.no_input per-agent policy overrides
    completionDefault?: string;
    completionDestinationKeys?: string[];
    completionSelected?: boolean;
    hangupMarkerStrategy: 'inherit' | 'extend' | 'replace';
    hangupEndCallMarkers: string[];
    knowledgeFolders?: string[];
    knowledgeEdited?: boolean;
    uneditedToolConfigs?: Record<string,unknown>;
    extraPassthrough: Record<string, unknown>; // extra keys we do not own (+ object-form in_call_http_tools)
    mcpJsonRaw: string;               // mcp_json preserved verbatim — NOTE: no runtime effect, MCP is configured globally not per-agent (audit LOW-T2)
    storedJson?: Partial<Record<'tools_json' | 'tool_configs_json' | 'hangup_policy_json', string>>;
    transferDestinationPolicy: ResourcePolicy;
    transferDestinationKeys: string[];
    googleCalendarPolicy: ResourcePolicy;
    googleCalendarKeys: string[];
    microsoftCalendarPolicy: ResourcePolicy;
    microsoftAccountKeys: string[];
    calendlyPolicy: ResourcePolicy;
    calendlyKeys: string[];
    voicemailMailboxPolicy: ResourcePolicy;
    voicemailMailboxKey: string;
}

const OWNED_EXTRA_KEYS = [
    'pipeline', 'background_music', 'connection_audio', 'pre_call_tools', 'post_call_tools',
    'in_call_http_tools', 'disable_global_pre_call_tools',
    'disable_global_in_call_tools', 'disable_global_post_call_tools',
    'no_input',
];

const asStrArray = (v: unknown): string[] =>
    Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string') : [];

const asString = (v: unknown): string => (typeof v === 'string' ? v : '');
const parsePolicy = (value: unknown): ResourcePolicy => asString(value) || 'inherit';
const isKnownPolicy = (value: ResourcePolicy): boolean =>
    value === 'inherit' || value === 'selected' || value === 'none';
const asObject = (v: unknown): Record<string, unknown> =>
    v && typeof v === 'object' && !Array.isArray(v) ? { ...(v as Record<string, unknown>) } : {};

const sanitizeNoInputOverrides = (raw: Record<string, unknown>): Record<string, unknown> => {
    const sanitized: Record<string, unknown> = {};
    const knownKeys = new Set([
        'enabled', 'inbound_enabled', 'outbound_enabled',
        'initial_timeout_sec', 'grace_timeout_sec', 'max_check_ins',
        'check_in_message', 'final_message',
        'timeout_action', 'fallback_destination', 'transfer_message',
    ]);
    const unsafePassthroughKeys = new Set(['__proto__', 'constructor', 'prototype']);

    for (const [key, value] of Object.entries(raw)) {
        if (!knownKeys.has(key) && !unsafePassthroughKeys.has(key)) sanitized[key] = value;
    }
    for (const key of ['enabled', 'inbound_enabled', 'outbound_enabled']) {
        if (typeof raw[key] === 'boolean') sanitized[key] = raw[key];
    }
    for (const key of ['initial_timeout_sec', 'grace_timeout_sec']) {
        const value = raw[key];
        if (typeof value === 'number' && Number.isFinite(value) && value >= 1 && value <= 3600) {
            sanitized[key] = value;
        }
    }
    const attempts = raw['max_check_ins'];
    if (typeof attempts === 'number' && Number.isInteger(attempts) && attempts >= 0 && attempts <= 10) {
        sanitized['max_check_ins'] = attempts;
    }
    for (const key of ['check_in_message', 'final_message']) {
        const value = raw[key];
        if (typeof value === 'string' && value.trim() && value.trim().length <= 500) {
            sanitized[key] = value.trim();
        }
    }
    for (const key of ['timeout_action', 'fallback_destination', 'transfer_message']) {
        // Preserve unsupported/stale values visibly; the API remains authoritative.
        if (typeof raw[key] === 'string' && raw[key].trim()) sanitized[key] = raw[key].trim();
    }
    return sanitized;
};

function safeParseObject(raw?: string | null): Record<string, unknown> {
    if (!raw || !raw.trim()) return {};
    try {
        const v = JSON.parse(raw);
        return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
    } catch {
        return {};
    }
}

export interface AgentLike {
    provider?: string | null;
    tools_json?: string | null;
    mcp_json?: string | null;
    extra_json?: string | null;
    tool_configs_json?: string | null;
    hangup_policy_json?: string | null;
}

// Keep the exact stored JSON in extraPassthrough until an operator edits this field.
// An invalid restored element like "en,ru" must never become two active hints.
function callerLanguageDraft(raw: unknown): string {
    if (raw == null) return '';
    if (Array.isArray(raw) && raw.every(code => typeof code === 'string' && code.trim() && !code.includes(','))) {
        return raw.join(', ');
    }
    return JSON.stringify(raw);
}

export function parseAgentConfig(agent: AgentLike | null | undefined): AgentToolState {
    const storedJson: AgentToolState['storedJson'] = {};
    for (const column of ['tools_json', 'tool_configs_json', 'hangup_policy_json'] as const) {
        const raw = agent?.[column];
        const marker = raw && safeParseObject(raw).__ava_stored_json__;
        if (raw && typeof marker === 'string' && marker.includes('«secret:')) {
            storedJson[column] = raw;
        }
    }
    // Legacy Context imports can store a tool-to-settings object. The tool
    // picker edits a list, so preserve this form until a replacement is chosen.
    if (agent?.tools_json?.trimStart().startsWith('{')) storedJson.tools_json = agent.tools_json;
    const extra = safeParseObject(agent?.extra_json);
    const toolConfigs = safeParseObject(agent?.tool_configs_json);
    const hangupPolicy = safeParseObject(agent?.hangup_policy_json);
    const rawHangupStrategy = asString(hangupPolicy['strategy']);
    const hangupMarkerStrategy = rawHangupStrategy === 'extend' || rawHangupStrategy === 'replace'
        ? rawHangupStrategy : 'inherit';
    const transferConfig = asObject(toolConfigs['transfer']);
    const rawTransferPolicy = asString(transferConfig['destination_policy']);
    const transferDestinationPolicy = parsePolicy(rawTransferPolicy);
    const googleConfig = asObject(toolConfigs['google_calendar']);
    const rawGooglePolicy = asString(googleConfig['calendar_policy']);
    const googleCalendarPolicy = parsePolicy(rawGooglePolicy);
    const microsoftConfig = asObject(toolConfigs['microsoft_calendar']);
    const rawMicrosoftPolicy = asString(microsoftConfig['account_policy']);
    const microsoftCalendarPolicy = parsePolicy(rawMicrosoftPolicy);
    const voicemailConfig = asObject(toolConfigs['voicemail']);
    const rawVoicemailPolicy = asString(voicemailConfig['mailbox_policy']);
    const voicemailMailboxPolicy = parsePolicy(rawVoicemailPolicy);

    const ichRaw = extra['in_call_http_tools'];
    const ichIsObject = !!ichRaw && typeof ichRaw === 'object' && !Array.isArray(ichRaw);

    const passthrough: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(extra)) {
        if (!OWNED_EXTRA_KEYS.includes(k)) passthrough[k] = v;
    }
    // Object-form in_call_http_tools is preserved verbatim (the picker shows its keys read-only).
    if (ichIsObject) passthrough['in_call_http_tools'] = ichRaw;

    let inCallTools: string[] = [];
    if (agent?.tools_json && agent.tools_json.trim()) {
        const toolMap = safeParseObject(agent.tools_json);
        if (storedJson.tools_json) {
            if (!toolMap.__ava_stored_json__) inCallTools = Object.keys(toolMap);
        } else {
            try { inCallTools = asStrArray(JSON.parse(agent.tools_json)); } catch { inCallTools = []; }
        }
    }

    return {
        provider: agent?.provider || '',
        pipeline: asString(extra['pipeline']),
        inCallTools,
        inCallHttpTools: ichIsObject ? Object.keys(ichRaw as object) : asStrArray(ichRaw),
        inCallHttpToolsIsObject: ichIsObject,
        preCallTools: asStrArray(extra['pre_call_tools']),
        postCallTools: asStrArray(extra['post_call_tools']),
        disableGlobalPreCall: asStrArray(extra['disable_global_pre_call_tools']),
        disableGlobalInCall: asStrArray(extra['disable_global_in_call_tools']),
        disableGlobalPostCall: asStrArray(extra['disable_global_post_call_tools']),
        backgroundMusic: asString(extra['background_music']),
        connectionAudio: asString(extra['connection_audio']),
        inputLanguageCodes: callerLanguageDraft(extra['input_language_codes']),
        noInput: asObject(extra['no_input']),
        completionDefault: asString(asObject(toolConfigs['hangup_call'])['default_next_step']),
        completionSelected: Object.prototype.hasOwnProperty.call(asObject(toolConfigs['hangup_call']), 'destination_keys'),
        completionDestinationKeys: asStrArray(asObject(toolConfigs['hangup_call'])['destination_keys']),
        hangupMarkerStrategy,
        hangupEndCallMarkers: hangupMarkerStrategy === 'inherit'
            ? [] : asStrArray(hangupPolicy['end_call']),
        extraPassthrough: passthrough,
        mcpJsonRaw: agent?.mcp_json || '',
        storedJson,
        knowledgeFolders: asStrArray(asObject(toolConfigs.search_knowledge).folders),
        uneditedToolConfigs: Object.fromEntries(Object.entries(toolConfigs).filter(([key]) =>
            !['transfer','google_calendar','microsoft_calendar','calendly_calendar','voicemail'].includes(key))),
        transferDestinationPolicy,
        transferDestinationKeys: transferDestinationPolicy === 'selected' || !isKnownPolicy(transferDestinationPolicy)
            ? asStrArray(transferConfig['destination_keys']) : [],
        googleCalendarPolicy,
        googleCalendarKeys: googleCalendarPolicy === 'selected' || !isKnownPolicy(googleCalendarPolicy)
            ? asStrArray(googleConfig['calendar_keys']) : [],
        microsoftCalendarPolicy,
        calendlyPolicy: parsePolicy(asObject(toolConfigs['calendly_calendar'])['appointment_policy'] ?? 'inherit'),
        calendlyKeys: asStrArray(asObject(toolConfigs['calendly_calendar'])['appointment_keys']),
        microsoftAccountKeys: microsoftCalendarPolicy === 'selected' || !isKnownPolicy(microsoftCalendarPolicy)
            ? asStrArray(microsoftConfig['account_keys']) : [],
        voicemailMailboxPolicy,
        voicemailMailboxKey: voicemailMailboxPolicy === 'selected' || !isKnownPolicy(voicemailMailboxPolicy)
            ? asString(voicemailConfig['mailbox_key']) : '',
    };
}

export interface SerializedAgentConfig {
    provider: string;
    tools_json: string | null;
    mcp_json: string | null;
    extra_json: string | null;
    tool_configs_json: string | null;
    hangup_policy_json: string | null;
}

// Validate edits separately so a malformed restored value can still be compared and repaired.
export function validCallerLanguages(value: string): boolean {
    // Match the supported language[-Script][-REGION] subset in Core.
    if (!value.trim()) return true;
    const tags = value.split(',').map(code => code.trim());
    return new Set(tags.map(code => code.toLowerCase())).size <= 250 &&
        tags.every(code => /^[a-z]{2,3}(?:-[a-z]{4})?(?:-(?:[a-z]{2}|[0-9]{3}))?$/i.test(code));
}

export function serializeAgentConfig(state: AgentToolState): SerializedAgentConfig {
    const extra: Record<string, unknown> = { ...state.extraPassthrough };

    const setArr = (key: string, arr: string[]) => { if (arr.length) extra[key] = arr; else delete extra[key]; };
    const setStr = (key: string, val: string) => { if (val.trim()) extra[key] = val.trim(); else delete extra[key]; };

    setStr('pipeline', state.pipeline);
    setStr('background_music', state.backgroundMusic);
    setStr('connection_audio', state.connectionAudio);
    if (state.inputLanguageCodes !== callerLanguageDraft(extra['input_language_codes'])) {
        const languages = state.inputLanguageCodes.trim() ? state.inputLanguageCodes.split(',').map(code => code.trim()) : [];
        const seen = new Set<string>();
        setArr('input_language_codes', languages.filter(code => {
            if (seen.has(code.toLowerCase())) return false;
            seen.add(code.toLowerCase());
            return true;
        }));
    }
    setArr('pre_call_tools', state.preCallTools);
    setArr('post_call_tools', state.postCallTools);
    if (!state.inCallHttpToolsIsObject) setArr('in_call_http_tools', state.inCallHttpTools);
    setArr('disable_global_pre_call_tools', state.disableGlobalPreCall);
    setArr('disable_global_in_call_tools', state.disableGlobalInCall);
    setArr('disable_global_post_call_tools', state.disableGlobalPostCall);
    const noInput = sanitizeNoInputOverrides(state.noInput);
    if (Object.keys(noInput).length) extra['no_input'] = noInput;
    else delete extra['no_input'];

    const toolConfigs: Record<string, unknown> = {...state.uneditedToolConfigs};
    if (state.knowledgeEdited) {
        toolConfigs.search_knowledge = {folders:state.knowledgeFolders??[]};
    }
    const savedCompletion = asObject(toolConfigs.hangup_call);
    const completionChanged = (state.completionDefault || '') !== asString(savedCompletion.default_next_step)
        || !!state.completionSelected !== Object.prototype.hasOwnProperty.call(savedCompletion, 'destination_keys')
        || JSON.stringify(state.completionDestinationKeys || []) !== JSON.stringify(asStrArray(savedCompletion.destination_keys));
    if (completionChanged) {
        // Edit only the completion fields we own; unrelated future restrictions
        // survive. Returning both controls to inherit removes the old override.
        delete savedCompletion.default_next_step;
        delete savedCompletion.destination_keys;
        if (state.completionDefault) savedCompletion.default_next_step = state.completionDefault;
        if (state.completionSelected) savedCompletion.destination_keys = [...new Set(state.completionDestinationKeys || [])];
        if (Object.keys(savedCompletion).length) toolConfigs.hangup_call = savedCompletion;
        else delete toolConfigs.hangup_call;
    }
    if (state.calendlyPolicy && state.calendlyPolicy !== 'inherit') {
        toolConfigs.calendly_calendar = {
            appointment_policy: state.calendlyPolicy,
            appointment_keys: state.calendlyPolicy === 'selected' ? [...new Set(state.calendlyKeys)] : [],
        };
    }
    if (state.transferDestinationPolicy !== 'inherit') {
        toolConfigs.transfer = {
            destination_policy: state.transferDestinationPolicy,
            destination_keys: state.transferDestinationPolicy === 'selected' || !isKnownPolicy(state.transferDestinationPolicy)
                ? [...new Set(state.transferDestinationKeys.map((key) => key.trim()).filter(Boolean))]
                : [],
        };
    }
    if (state.googleCalendarPolicy !== 'inherit') {
        toolConfigs.google_calendar = {
            calendar_policy: state.googleCalendarPolicy,
            calendar_keys: state.googleCalendarPolicy === 'selected' || !isKnownPolicy(state.googleCalendarPolicy)
                ? [...new Set(state.googleCalendarKeys.map((key) => key.trim()).filter(Boolean))]
                : [],
        };
    }
    if (state.microsoftCalendarPolicy !== 'inherit') {
        toolConfigs.microsoft_calendar = {
            account_policy: state.microsoftCalendarPolicy,
            account_keys: state.microsoftCalendarPolicy === 'selected' || !isKnownPolicy(state.microsoftCalendarPolicy)
                ? [...new Set(state.microsoftAccountKeys.map((key) => key.trim()).filter(Boolean))]
                : [],
        };
    }
    if (state.voicemailMailboxPolicy !== 'inherit') {
        toolConfigs.voicemail = {
            mailbox_policy: state.voicemailMailboxPolicy,
            mailbox_key: state.voicemailMailboxPolicy === 'selected' || !isKnownPolicy(state.voicemailMailboxPolicy)
                ? (state.voicemailMailboxKey.trim() || null) : null,
        };
    }

    let toolsJson = state.inCallTools.length ? JSON.stringify(state.inCallTools) : null;
    const storedTools = state.storedJson?.tools_json;
    if (storedTools) {
        const original = safeParseObject(storedTools);
        const names = Object.keys(original);
        if (original.__ava_stored_json__) {
            if (!state.inCallTools.length) toolsJson = storedTools;
        } else if (names.length === state.inCallTools.length && names.every(name => state.inCallTools.includes(name))) {
            toolsJson = storedTools;
        } else if (state.inCallTools.some(name => Object.prototype.hasOwnProperty.call(original, name))) {
            toolsJson = JSON.stringify(Object.fromEntries(state.inCallTools.map(name =>
                [name, Object.prototype.hasOwnProperty.call(original, name) ? original[name] : {}])));
        } else {
            toolsJson = JSON.stringify(state.inCallTools);
        }
    }

    return {
        provider: state.pipeline ? '' : state.provider,
        tools_json: toolsJson,
        mcp_json: state.mcpJsonRaw.trim() || null,
        extra_json: Object.keys(extra).length ? JSON.stringify(extra) : null,
        tool_configs_json: state.storedJson?.tool_configs_json ?? (Object.keys(toolConfigs).length ? JSON.stringify(toolConfigs) : null),
        hangup_policy_json: state.hangupMarkerStrategy === 'inherit' ? state.storedJson?.hangup_policy_json ?? null : JSON.stringify({
            strategy: state.hangupMarkerStrategy,
            end_call: [...new Set(state.hangupEndCallMarkers.map((marker) => marker.trim()).filter(Boolean))],
        }),
    };
}

type PhaseKey = 'pre_call' | 'in_call' | 'post_call';

export function phaseOf(tool: ToolDef): PhaseKey {
    if (tool.phase === 'pre_call') return 'pre_call';
    if (tool.phase === 'post_call') return 'post_call';
    return 'in_call';
}

function ownedListName(tool: ToolDef): keyof AgentToolState {
    const phase = phaseOf(tool);
    if (phase === 'pre_call') return 'preCallTools';
    if (phase === 'post_call') return 'postCallTools';
    return tool.source === 'http' ? 'inCallHttpTools' : 'inCallTools';
}

function disableListName(tool: ToolDef): keyof AgentToolState {
    const phase = phaseOf(tool);
    if (phase === 'pre_call') return 'disableGlobalPreCall';
    if (phase === 'post_call') return 'disableGlobalPostCall';
    return 'disableGlobalInCall';
}

export function isToolLocked(state: AgentToolState, tool: ToolDef): boolean {
    // Inline-configured in-call HTTP tools are preserved read-only (never clobbered).
    return state.inCallHttpToolsIsObject && phaseOf(tool) === 'in_call' && tool.source === 'http';
}

export function isToolChecked(state: AgentToolState, tool: ToolDef): boolean {
    if (isToolLocked(state, tool)) return true;
    if (tool.source === 'a2a') return [...state.inCallTools, ...state.inCallHttpTools].includes(tool.name);
    if (tool.is_global) return !(state[disableListName(tool)] as string[]).includes(tool.name);
    return (state[ownedListName(tool)] as string[]).includes(tool.name);
}

export function toggleTool(state: AgentToolState, tool: ToolDef): AgentToolState {
    if (isToolLocked(state, tool)) return state;
    if (tool.source === 'a2a') {
        const checked = isToolChecked(state, tool);
        return {
            ...state,
            inCallTools: checked ? state.inCallTools.filter(name => name !== tool.name) : [...state.inCallTools, tool.name],
            inCallHttpTools: state.inCallHttpTools.filter(name => name !== tool.name),
        };
    }
    const listName = tool.is_global ? disableListName(tool) : ownedListName(tool);
    const list = state[listName] as string[];
    const next = list.includes(tool.name) ? list.filter((n) => n !== tool.name) : [...list, tool.name];
    const toggled = { ...state, [listName]: next } as AgentToolState;
    return isToolChecked(toggled, tool) ? toggled : dropStaleScope(toggled, tool.name);
}

const TRANSFER_SCOPE_TOOLS = ['blind_transfer', 'attended_transfer', 'live_agent_transfer', 'check_extension_status'];

// An unticked tool keeps no resource scope, so ticking it again starts from inherit.
function dropStaleScope(state: AgentToolState, name: string): AgentToolState {
    if (TRANSFER_SCOPE_TOOLS.includes(name)) {
        return state.inCallTools.some(tool => TRANSFER_SCOPE_TOOLS.includes(tool))
            ? state : { ...state, transferDestinationPolicy: 'inherit', transferDestinationKeys: [] };
    }
    if (name === 'google_calendar') return { ...state, googleCalendarPolicy: 'inherit', googleCalendarKeys: [] };
    if (name === 'microsoft_calendar') return { ...state, microsoftCalendarPolicy: 'inherit', microsoftAccountKeys: [] };
    if (name === 'calendly_calendar') return { ...state, calendlyPolicy: 'inherit', calendlyKeys: [] };
    if (name === 'leave_voicemail') return { ...state, voicemailMailboxPolicy: 'inherit', voicemailMailboxKey: '' };
    return state;
}
