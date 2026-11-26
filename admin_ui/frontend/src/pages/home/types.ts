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
