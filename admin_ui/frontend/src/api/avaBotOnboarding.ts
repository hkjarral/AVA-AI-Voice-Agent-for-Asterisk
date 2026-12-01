import axios from 'axios';
import { loadConfigYaml } from '../utils/configCache';

/** Typed client for the AVA Bot guided setup. Every reader tolerates absent fields from older builds. */

export type Channel = 'telegram' | 'slack' | 'whatsapp';

export type ModelRow = { id: string; note?: string | null; tools?: boolean | null; deprecated?: boolean; snapshot?: boolean; retired?: boolean };
export type ModelList = {
    provider: string; source: 'vendor' | 'local' | 'static'; models: ModelRow[];
    error: { code: string; message: string } | null;
};
export type ModelCheckResult = {
    ok: boolean; listed?: boolean; tool_call?: boolean | null; latency_ms?: number | null;
    error?: { code: string; message: string } | null;
};
export type Restart = { required: boolean; started?: boolean; waiting_for_calls?: number; reason?: 'active_calls' | 'unavailable' | string | null };
export type SelectionResult = {
    enabled: boolean; provider: string | null; model: string | null;
    apply?: { hot_reload?: boolean; restart_required?: boolean }; restart?: Restart;
};
export type AddedKey = { provider: string; chat_base_url?: string; chat_model?: string; restart?: Restart };
export type Ineligible = { provider: string; reason: 'no_tools' | 'realtime' | 'unsupported_type' | 'no_model' | 'google' | string;
    /** A saved key that can be copied into an assistant entry for this vendor. */
    reuse_as?: string; reuse_from?: string };
export type AssistantStatus = {
    enabled: boolean; provider: string | null; providers: string[];
    model?: string | null; model_override?: boolean; ineligible?: Ineligible[];
};
export type TelegramCheck = { ok: true; name?: string; username?: string } | { ok: false; error?: 'rejected' | 'unreachable' };
export type WhatsAppService = { state: 'absent' | 'starting' | 'running' | 'failed' | 'stopping'; instance?: string | null; error?: string | null };
export type ChatGroup = {
    channel: Channel; group_id: string; title?: string | null; audience: 'counts' | 'call_content';
    state?: 'active' | 'pending'; reply_mode?: 'always' | 'addressed'; added_by_name?: string | null; installation_epoch?: number;
};
export type PickableGroup = { group_id: string; title?: string; members?: number };
export type LinkCode = { code: string; expires_at: number; expected_link_id?: string; start_url?: string };
/** The person's own call-card settings for one link; absent on older builds. */
export type CardField = 'time' | 'caller_number' | 'caller_name' | 'called_number' | 'agent' | 'duration'
    | 'transfer_destination' | 'outcome' | 'summary' | 'tool_warning' | 'recording_link';
/** Live call cards and card fields; older Core builds omit them. */
export type FeedOptions = { announce_answered?: boolean; card_fields?: CardField[]; separate_live_messages?: boolean };
export type LinkFeed = { level: FeedLevel; quiet_start: string | null; quiet_end: string | null; digest_at: string } & FeedOptions;
export type ChatLink = { id: string; channel: Channel; account_id?: string; external_id?: string; feed?: LinkFeed | null };
export type FeedLevel = 'every_call' | 'missed_failed' | 'digest_only';
/** The optional AVA agent beside the bot; `unavailable` when this deployment does not wire it. Absent on older builds. */
export type AgentSummary = {
    lane?: 'enabled' | 'off' | 'unknown';
    status: 'online' | 'installing' | 'offline' | 'not_installed' | 'unavailable' | string;
    install_error?: 'disabled' | 'failed' | null; install_error_detail?: string | null; last_report_at?: string | null;
};
export type Summary = {
    connection?: { channel: string | null; status: string; bot_reporting?: boolean; install_error?: 'disabled' | 'failed' | null; install_error_detail?: string | null; last_report_at?: string | null };
    agent?: AgentSummary;
    license?: { state: string | null; expires_at: string | null };
    onboarding?: { last_step: number | null; completed_at: string | null };
};

export const httpStatus = (error: unknown) => axios.isAxiosError(error) ? error.response?.status : undefined;
export const detail = (error: unknown) => {
    const data = axios.isAxiosError(error) ? error.response?.data as {detail?: unknown} | undefined : undefined;
    return typeof data?.detail === 'string' ? data.detail : undefined;
};

export const getAssistantStatus = async () => (await axios.get<AssistantStatus>('/api/assistant/status')).data;
export async function listModels(provider: string, signal?: AbortSignal): Promise<ModelList> {
    const {data} = await axios.get<ModelList>('/api/assistant/models', {params: {provider}, signal});
    return {provider, source: data?.source ?? 'static', models: Array.isArray(data?.models) ? data.models.filter(row => typeof row?.id === 'string') : [],
        error: data?.error ?? null};
}
/** One line for a pending engine restart, or '' when none is needed. */
export function restartLine(restart: Restart | undefined) {
    if (!restart?.required) return '';
    if (restart.started === false && restart.reason === 'unavailable') return 'Engine status unavailable.';
    const waiting = restart.waiting_for_calls ?? 0;
    return restart.started === false || waiting > 0 ? `Waiting for ${waiting} call${waiting === 1 ? '' : 's'} to finish before AVA restarts its engine.`
        : 'AVA restarts its engine · no calls in progress.';
}
/** The restart a selection save needs, if any. */
export const restartOf = (result: SelectionResult | undefined): Restart | undefined =>
    result?.restart ?? (result?.apply?.restart_required ? {required: true} : undefined);
/** Retry a queued engine restart (idempotent). */
export const retryRestart = async () => (await axios.post<Restart>('/api/assistant/restart', {})).data;
export const restartStatus = async () => (await axios.get<{pending?: boolean; last?: Restart | null}>('/api/assistant/restart')).data;

/** The default agent's text provider: its pipeline's LLM, else its own provider. Null when unknown. */
export async function defaultAgentTextProvider(): Promise<string | null> {
    const {data} = await axios.get<{is_default?: number; provider?: string; extra_json?: unknown}[]>('/api/agents');
    const agent = Array.isArray(data) ? data.find(row => row?.is_default === 1) : undefined;
    if (!agent) return null;
    let pipeline: unknown;
    try { pipeline = (typeof agent.extra_json === 'string' ? JSON.parse(agent.extra_json) : agent.extra_json as {pipeline?: unknown})?.pipeline; }
    catch { pipeline = undefined; }
    const name = typeof pipeline === 'string' ? pipeline : agent.provider;
    const {config} = await loadConfigYaml();
    const llm = name ? (config as {pipelines?: Record<string, {llm?: unknown}>})?.pipelines?.[name]?.llm : undefined;
    return typeof llm === 'string' ? llm : typeof agent.provider === 'string' ? agent.provider : null;
}
export const checkModel = async (provider: string, model: string) =>
    (await axios.post<ModelCheckResult>('/api/assistant/models/check', {provider, model})).data;
export const saveSelection = async (enabled: boolean, provider: string | null, model: string | null) =>
    (await axios.put<SelectionResult>('/api/assistant/selection', {enabled, provider, model})).data;
export const addKey = async (vendor: string, api_key: string, base_url: string | null) =>
    (await axios.post<AddedKey>('/api/assistant/keys', {vendor, api_key, base_url, label: null})).data;
/** Create an assistant entry from a key already saved under another provider; the key never reaches the browser. */
export const reuseKey = async (vendor: string, reuse_from: string) =>
    (await axios.post<AddedKey>('/api/assistant/keys', {vendor, reuse_from})).data;

export const getSummary = async () => (await axios.get<Summary>('/api/ava-bot/summary')).data;
/** Repairs the one optional package while preserving captured lane intent. */
export const retryInstall = async () => (await axios.post<{status?: string; agent?: {status?: string}}>('/api/chat/bot/retry', {})).data;
export const getAgentSwitch = async () => (await axios.get<{enabled: boolean}>('/api/assistant/agent')).data;
export const saveAgentSwitch = async (enabled: boolean) => (await axios.put<{enabled: boolean}>('/api/assistant/agent', {enabled})).data;
/** Progress counters only; failures never interrupt the flow. */
export function reportStep(step: number, outcome: 'entered' | 'completed' | 'abandoned' | 'error', channel: Channel | null) {
    void axios.post('/api/ava-bot/onboarding', {step, outcome, channel}).catch(() => undefined);
}

export const checkTelegram = async (token: string) =>
    (await axios.post<TelegramCheck>('/api/chat/bot/telegram/check', {token}, {timeout: 12_000})).data;
export const slackManifest = async () =>
    (await axios.get<{manifest: unknown; display_name?: string}>('/api/chat/bot/channels/slack/manifest')).data;

export const whatsappService = async () => (await axios.get<WhatsAppService>('/api/chat/bot/channels/whatsapp/service')).data;
export const controlWhatsappService = async (action: 'start' | 'stop') =>
    (await axios.post<WhatsAppService>('/api/chat/bot/channels/whatsapp/service', {action})).data;
export async function whatsappGroups(): Promise<PickableGroup[]> {
    const {data} = await axios.get<{groups?: PickableGroup[]}>('/api/chat/bot/channels/whatsapp/groups');
    return Array.isArray(data?.groups) ? data.groups : [];
}

export async function listGroups(): Promise<ChatGroup[]> {
    const {data} = await axios.get<ChatGroup[]>('/api/chat/groups');
    return Array.isArray(data) ? data : [];
}
const groupPath = (channel: string, id: string) => '/api/chat/groups/' + channel + '/' + encodeURIComponent(id);
export const allowPendingGroup = async (row: ChatGroup, audience: ChatGroup['audience']) =>
    (await axios.post<ChatGroup>(groupPath(row.channel, row.group_id) + '/allow', {audience})).data;
export const updateGroup = async (row: ChatGroup, change: Partial<Pick<ChatGroup, 'audience' | 'reply_mode'>>) =>
    (await axios.patch<ChatGroup>(groupPath(row.channel, row.group_id), change)).data;
export const pauseGroups = async (paused: boolean) =>
    (await axios.put<{paused: boolean}>('/api/chat/groups/pause', {paused})).data;

export const setFeed = async (channel: Channel, level: FeedLevel) =>
    (await axios.put<{level: FeedLevel}>('/api/chat/me/feed', {channel, level})).data;
/** Change the caller's own live-card switch or card fields on `channel` without touching the level. */
export const setFeedOptions = async (channel: Channel, options: FeedOptions) =>
    (await axios.put<{level: FeedLevel; digest_at: string} & FeedOptions>('/api/chat/me/feed', {channel, ...options})).data;
/** Set the reply language for the caller's own link on `channel`; null returns to Auto. */
export const setReplyLanguage = async (channel: Channel, language: string | null) =>
    (await axios.put('/api/chat/me/language', {channel, language})).data;
export async function welcomePreview(): Promise<string | null> {
    const {data} = await axios.get<{text?: string}>('/api/chat/me/welcome-preview');
    return typeof data?.text === 'string' && data.text.trim() ? data.text : null;
}
export const issueCode = async (channel: Channel) => (await axios.post<LinkCode>('/api/chat/me/codes', {channel})).data;
/** The signed-in account's own links. */
export async function ownLinks(): Promise<ChatLink[]> {
    const {data} = await axios.get<ChatLink[] | {links?: ChatLink[]}>('/api/chat/me/links');
    const rows = Array.isArray(data) ? data : data?.links;
    return Array.isArray(rows) ? rows : [];
}
export async function listLinks(): Promise<ChatLink[]> {
    const {data} = await axios.get<ChatLink[] | {links?: ChatLink[]}>('/api/chat/links');
    const rows = Array.isArray(data) ? data : data?.links;
    return Array.isArray(rows) ? rows : [];
}
