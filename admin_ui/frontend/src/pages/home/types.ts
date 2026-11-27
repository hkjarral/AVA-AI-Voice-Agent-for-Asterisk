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
    window: { since: string; until: string; hours: 24; timezone: 'UTC' }; observed_at: string;
    history: { state: 'ready' | 'unavailable' | 'forbidden'; total: number | null;
        outcomes: Record<'completed' | 'transferred' | 'abandoned' | 'no_response' | 'failed' | 'unknown', number> | null;
        duration: { average_seconds: number | null; sample_calls: number; denominator: string };
        latency: { median_ms: number | null; sample_calls: number; sample_turns: number; coverage: 'pipeline_calls_only'; definition: string };
        recent_calls: OverviewCall[] };
    arrivals: { state: 'ready' | 'unavailable' | 'forbidden'; minutes: 5 | 30; bucket_seconds: 60; buckets: { since: string; calls: number }[] };
    agents: { state: 'ready' | 'unavailable'; enabled: number | null; disabled: number | null; total: number | null; issues: number | null;
        rows: { slug: string; name: string; enabled: boolean; issues: { code: string; detail: string; href: string }[] }[] };
};

/** Reject incomplete API responses before rendering independent Dashboard sections. */
export function isOverview(value: unknown): value is Overview {
    const record = (item: unknown): item is Record<string, any> => !!item && typeof item === 'object' && !Array.isArray(item);
    const count = (item: unknown) => item === null || (typeof item === 'number' && Number.isFinite(item) && item >= 0);
    if (!record(value) || !record(value.window) || !record(value.history) || !record(value.agents) || !record(value.arrivals)) return false;
    const {window, history, agents, arrivals} = value;
    if (window.hours !== 24 || window.timezone !== 'UTC' || typeof window.since !== 'string' || typeof window.until !== 'string') return false;
    if (!['ready','unavailable','forbidden'].includes(history.state) || !record(history.duration) || !record(history.latency) || !Array.isArray(history.recent_calls)) return false;
    if (!count(history.total) || !count(history.duration.average_seconds) || !count(history.duration.sample_calls) || !count(history.latency.median_ms) || !count(history.latency.sample_calls) || !count(history.latency.sample_turns)) return false;
    if (history.state === 'ready' && (!record(history.outcomes) || !['completed','transferred','abandoned','no_response','failed','unknown'].every(key => count(history.outcomes[key])))) return false;
    if (!history.recent_calls.every((call: unknown) => record(call) && (call.record_id === null || typeof call.record_id === 'string') && (call.start_time === null || typeof call.start_time === 'string') && count(call.duration_seconds) && typeof call.agent_name === 'string' && typeof call.outcome === 'string' && (call.caller_label === null || typeof call.caller_label === 'string'))) return false;
    if (!['ready','unavailable'].includes(agents.state) || !['enabled','disabled','total','issues'].every(key => count(agents[key])) || !Array.isArray(agents.rows)) return false;
    if (!agents.rows.every((agent: unknown) => record(agent) && typeof agent.slug === 'string' && typeof agent.name === 'string' && typeof agent.enabled === 'boolean' && Array.isArray(agent.issues) && agent.issues.every((issue: unknown) => record(issue) && typeof issue.code === 'string' && typeof issue.detail === 'string' && typeof issue.href === 'string'))) return false;
    return ['ready','unavailable','forbidden'].includes(arrivals.state) && [5,30].includes(arrivals.minutes) && Array.isArray(arrivals.buckets) && arrivals.buckets.every((bucket: unknown) => record(bucket) && typeof bucket.since === 'string' && count(bucket.calls));
}
