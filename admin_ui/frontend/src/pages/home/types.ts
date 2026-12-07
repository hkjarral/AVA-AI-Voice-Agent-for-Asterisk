export type Alert = {
    id: string;
    kind: string;
    subject: string;
    summary: string;
    detail: string;
    href: string;
    state: 'open' | 'acknowledged' | 'resolved';
    last_seen: string;
    severity: 'danger' | 'warning' | 'info';
};
export type Checklist = {
    dismissed: boolean;
    show_chat_card?: boolean;
    whats_new?: { available: boolean; dismissed: boolean; pending?: { agents: boolean; asterisk: boolean; chat: boolean } };
    items: {
        id: string;
        label: string;
        href: string;
        detail: string;
        state: 'done' | 'todo' | 'unknown';
    }[];
};
export type Agent = {
    slug: string;
    calls: number;
    failed: number;
    unknown: number;
    outcomes: string[];
};
export type Call = {
    call_id: string;
    context_name?: string;
    start_time: string | null;
    duration_seconds: number;
    outcome?: string;
    caller_number?: string;
};
export type Stats = { total: number; completed: number; transferred: number; window_hours: number };
export type Latency = {
    window_hours: number;
    stacks: { stack: string; samples: number; median_ms: number }[];
};
export type Activity = {
    active_calls: number | null;
    buckets: { calls: number; successful: number }[] | null;
};
export type Health = { state: string; components: { name: string; state: string }[]; checks?: { id: string; title: string; status: string; detail: string; fix: string; source: string }[] };

export type EngineRecovery = {
    state: 'recovery_configuration' | 'unverified';
    message: string;
    guidance: string;
    host_command: string | null;
    inspection_command?: string | null;
    reason?: string | null;
    steps?: string[];
};

export type OverviewCall = {
    record_id: string | null; start_time: string | null; duration_seconds: number | null;
    outcome: string; caller_label: string | null; agent_slug: string | null;
    has_transcript?: boolean | null; has_recording?: boolean | null; agent_name: string; agent_join_state: 'matched' | 'unmatched';
};
export type Overview = {
    period_counts?: Record<'24h' | '7d' | '30d' | 'all', number> | null;
    window: { since: string; until: string; hours: 24 | 168 | 720; timezone: 'UTC' } | { since: null; until: string; hours: null; label: 'all'; timezone: 'UTC' }; observed_at: string;
    history: { hangup?: {caller:number;ava:number;unknown:number} | null; state: 'ready' | 'unavailable' | 'forbidden'; total: number | null;
        outcomes: Record<'completed' | 'transferred' | 'abandoned' | 'no_response' | 'failed' | 'unknown', number> | null;
        duration: { average_seconds: number | null; median_seconds: number | null; sample_calls: number; denominator: string };
        latency: { median_ms: number | null; sample_calls: number; sample_turns: number; coverage: 'pipeline_calls_only'; definition: string };
        recent_calls: OverviewCall[]; attention_calls?: OverviewCall[]; attention_total?: number | null };
    arrivals: { state: 'ready' | 'unavailable' | 'forbidden'; minutes: number; bucket_seconds: number; buckets: { since: string; calls: number }[] };
    agents: { state: 'ready' | 'unavailable'; enabled: number | null; disabled: number | null; total: number | null; issues: number | null;
        rows: { slug: string; name: string; enabled: boolean; issues: { code: string; detail: string; href: string }[] }[] };
};

export type OverviewHistory = Pick<Overview, 'window' | 'observed_at' | 'history' | 'period_counts'> & Partial<Pick<Overview, 'arrivals'>>;
export type OverviewAgents = Pick<Overview, 'observed_at' | 'agents'>;
export type OverviewCardData = Partial<Pick<Overview, 'history' | 'agents' | 'arrivals'>>;

const record = (item: unknown): item is Record<string, any> => !!item && typeof item === 'object' && !Array.isArray(item);
const count = (item: unknown) => item === null || (typeof item === 'number' && Number.isFinite(item) && item >= 0);
function validHistory(history: unknown): history is Overview['history'] {
    if (!record(history) || !['ready','unavailable','forbidden'].includes(history.state) || !record(history.duration) || !record(history.latency) || !Array.isArray(history.recent_calls)) return false;
    if (history.hangup === null && history.state === 'ready') return false;
    if (history.hangup != null && (!record(history.hangup) || !['caller','ava','unknown'].every(key => Number.isInteger(history.hangup[key]) && history.hangup[key] >= 0))) return false;
    if (!count(history.total) || !count(history.duration.average_seconds) || !count(history.duration.median_seconds) || !count(history.duration.sample_calls) || !count(history.latency.median_ms) || !count(history.latency.sample_calls) || !count(history.latency.sample_turns)) return false;
    if (history.state === 'ready' && (!record(history.outcomes) || !['completed','transferred','abandoned','no_response','failed','unknown'].every(key => count(history.outcomes[key])))) return false;
    const validCall = (call: unknown) => record(call) && (call.record_id === null || typeof call.record_id === 'string') && (call.start_time === null || typeof call.start_time === 'string') && count(call.duration_seconds) && typeof call.agent_name === 'string' && typeof call.outcome === 'string' && (call.caller_label === null || typeof call.caller_label === 'string');
    return history.recent_calls.every(validCall) && (history.attention_calls === undefined || (Array.isArray(history.attention_calls) && history.attention_calls.length <= 10 && history.attention_calls.every(validCall))) && (history.attention_total === undefined || count(history.attention_total));
}
export function isOverviewArrivals(arrivals: unknown): arrivals is Overview['arrivals'] {
    return record(arrivals) && ['ready','unavailable','forbidden'].includes(arrivals.state) && [30,60,180,360,720,1440].includes(arrivals.minutes) && Number.isFinite(arrivals.bucket_seconds) && arrivals.bucket_seconds > 0 && Array.isArray(arrivals.buckets) && arrivals.buckets.every((bucket: unknown) => record(bucket) && typeof bucket.since === 'string' && count(bucket.calls));
}
/** Parse each independent read without trusting unrelated sections in its response. */
export function parseOverviewHistory(value: unknown): OverviewHistory | null {
    if (!record(value) || !record(value.window) || typeof value.observed_at !== 'string' || !validHistory(value.history)) return null;
    const window = value.window;
    if (window.timezone !== 'UTC' || typeof window.until !== 'string') return null;
    if (window.hours === null ? window.since !== null || window.label !== 'all' : ![24,168,720].includes(window.hours) || typeof window.since !== 'string') return null;
    const periods = value.period_counts;
    if (periods != null && (!record(periods) || !['24h','7d','30d','all'].every(key => Number.isInteger(periods[key]) && periods[key] >= 0))) return null;
    return {window:window as Overview['window'], observed_at:value.observed_at, history:value.history,
        ...(periods !== undefined ? {period_counts:periods as Overview['period_counts']} : {}),
        ...(isOverviewArrivals(value.arrivals) ? {arrivals:value.arrivals} : {})};
}
export function parseOverviewAgents(value: unknown): OverviewAgents | null {
    if (!record(value) || typeof value.observed_at !== 'string' || !record(value.agents)) return null;
    const agents = value.agents;
    if (!['ready','unavailable'].includes(agents.state) || !['enabled','disabled','total','issues'].every(key => count(agents[key])) || !Array.isArray(agents.rows)) return null;
    if (!agents.rows.every((agent: unknown) => record(agent) && typeof agent.slug === 'string' && typeof agent.name === 'string' && typeof agent.enabled === 'boolean' && Array.isArray(agent.issues) && agent.issues.every((issue: unknown) => record(issue) && typeof issue.code === 'string' && typeof issue.detail === 'string' && typeof issue.href === 'string'))) return null;
    return {observed_at:value.observed_at, agents:agents as Overview['agents']};
}
export function parseOverviewArrivals(value: unknown): Overview['arrivals'] | null {
    return record(value) && isOverviewArrivals(value.arrivals) ? value.arrivals : null;
}
/** Compatibility validator for callers requesting the original complete projection. */
export function isOverview(value: unknown): value is Overview {
    return !!parseOverviewHistory(value) && !!parseOverviewAgents(value) && !!parseOverviewArrivals(value);
}
