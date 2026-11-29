import type { Route } from '../utils/topologyModel';

export type TranscriptCapability = 'finals' | 'finals_lagged' | 'finals_no_corrections' | 'none';
export type LiveTranscriptMessage = {
    id: number;
    seq: number;
    rev: number;
    role: 'caller' | 'ava';
    text: string;
    at: string;
    final: boolean;
    corrected: boolean;
    interrupted: boolean;
};
export type LiveTranscriptRoute = Omit<Route, 'components'> & {
    components: Partial<Record<'stt' | 'llm' | 'tts', string | null>>;
};
export type LiveTranscriptData = {
    reference: string;
    state: 'waiting' | 'live' | 'ended';
    agent_slug: string;
    effective_route: LiveTranscriptRoute;
    started_at: string;
    observed_at: string;
    capability: TranscriptCapability;
    history_stored: boolean;
    history_record_id: string | null;
    cursor: number;
    reset: boolean;
    truncated: boolean;
    messages: LiveTranscriptMessage[];
};
export type LiveTranscriptOptions = { token: string; signal?: AbortSignal };
export type LiveTranscriptTransport = (
    reference: string,
    after: number,
    options: LiveTranscriptOptions
) => Promise<LiveTranscriptData>;

export class LiveTranscriptError extends Error {
    constructor(
        public readonly status: number,
        public readonly retryAfterMs = 1000
    ) {
        super(status === 0 ? 'Invalid live transcript response' : 'Live transcript request failed');
        this.name = 'LiveTranscriptError';
    }
}

const object = (value: unknown): value is Record<string, unknown> =>
    typeof value === 'object' && value !== null && !Array.isArray(value);
const integer = (value: unknown, minimum = 0): value is number =>
    Number.isSafeInteger(value) && (value as number) >= minimum;
const nullableString = (value: unknown): value is string | null =>
    value === null || typeof value === 'string';
const iso = (value: unknown): value is string =>
    typeof value === 'string' &&
    /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value) &&
    Number.isFinite(Date.parse(value));
const invalid = (): never => {
    throw new LiveTranscriptError(0);
};

// Project the public DTO explicitly. Unexpected fields never enter component state.
function route(value: unknown): LiveTranscriptRoute {
    if (
        !object(value) ||
        typeof value.kind !== 'string' ||
        !['provider', 'pipeline', 'unresolved'].includes(value.kind) ||
        typeof value.mode !== 'string' ||
        !['full_agent', 'pipeline', 'hybrid', 'fully_local', 'unresolved'].includes(value.mode) ||
        !nullableString(value.provider_instance) ||
        !nullableString(value.provider_kind) ||
        !nullableString(value.pipeline_name) ||
        !object(value.components)
    )
        return invalid();
    const components: LiveTranscriptRoute['components'] = {};
    for (const key of ['stt', 'llm', 'tts'] as const) {
        if (value.components[key] !== undefined) {
            if (!nullableString(value.components[key])) return invalid();
            components[key] = value.components[key];
        }
    }
    const result: LiveTranscriptRoute = {
        kind: value.kind as Route['kind'],
        mode: value.mode as Route['mode'],
        provider_instance: value.provider_instance,
        provider_kind: value.provider_kind,
        pipeline_name: value.pipeline_name,
        components,
    };
    if (value.local_components !== undefined) {
        if (
            !Array.isArray(value.local_components) ||
            !value.local_components.every(key => ['stt', 'llm', 'tts'].includes(key))
        )
            return invalid();
        result.local_components = value.local_components;
    }
    return result;
}

export function parseLiveTranscript(value: unknown, reference: string): LiveTranscriptData {
    if (
        !object(value) ||
        value.reference !== reference ||
        typeof value.state !== 'string' ||
        !['waiting', 'live', 'ended'].includes(value.state) ||
        typeof value.agent_slug !== 'string' ||
        !iso(value.started_at) ||
        !iso(value.observed_at) ||
        typeof value.capability !== 'string' ||
        !['finals', 'finals_lagged', 'finals_no_corrections', 'none'].includes(value.capability) ||
        typeof value.history_stored !== 'boolean' ||
        !nullableString(value.history_record_id) ||
        !integer(value.cursor) ||
        typeof value.reset !== 'boolean' ||
        typeof value.truncated !== 'boolean' ||
        !Array.isArray(value.messages) ||
        value.messages.length > 500
    )
        return invalid();
    const cursor = value.cursor;
    const messages = value.messages.map((entry: unknown): LiveTranscriptMessage => {
        if (
            !object(entry) ||
            !integer(entry.id, 1) ||
            !integer(entry.seq, 1) ||
            entry.seq > cursor ||
            !integer(entry.rev, 1) ||
            typeof entry.role !== 'string' ||
            !['caller', 'ava'].includes(entry.role) ||
            typeof entry.text !== 'string' ||
            !iso(entry.at) ||
            typeof entry.final !== 'boolean' ||
            typeof entry.corrected !== 'boolean' ||
            typeof entry.interrupted !== 'boolean'
        )
            return invalid();
        return {
            id: entry.id,
            seq: entry.seq,
            rev: entry.rev,
            role: entry.role as LiveTranscriptMessage['role'],
            text: entry.text,
            at: entry.at,
            final: entry.final,
            corrected: entry.corrected,
            interrupted: entry.interrupted,
        };
    });
    return {
        reference,
        state: value.state as LiveTranscriptData['state'],
        agent_slug: value.agent_slug,
        effective_route: route(value.effective_route),
        started_at: value.started_at,
        observed_at: value.observed_at,
        capability: value.capability as TranscriptCapability,
        history_stored: value.history_stored,
        history_record_id: value.history_record_id,
        cursor,
        reset: value.reset,
        truncated: value.truncated,
        messages,
    };
}

export const getLiveTranscript: LiveTranscriptTransport = async (
    reference,
    after,
    { token, signal }
) => {
    if (!/^[a-f0-9]{16}$/.test(reference) || !integer(after) || !token)
        throw new LiveTranscriptError(0);
    const response = await fetch(`/api/calls/live/${reference}?after=${after}`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: 'no-store',
        signal,
    });
    if (!response.ok) {
        const retry = response.headers.get('Retry-After');
        const seconds =
            retry !== null && /^\d+(?:\.\d+)?$/.test(retry) ? Number(retry) * 1000 : NaN;
        const delay = Number.isFinite(seconds)
            ? seconds
            : retry
              ? Date.parse(retry) - Date.now()
              : NaN;
        throw new LiveTranscriptError(
            response.status,
            Number.isFinite(delay) ? Math.max(1000, delay) : 1000
        );
    }
    let value: unknown;
    try {
        const body = await response.text();
        if (new TextEncoder().encode(body).byteLength > 65536) return invalid();
        value = JSON.parse(body);
    } catch {
        return invalid();
    }
    return parseLiveTranscript(value, reference);
};
