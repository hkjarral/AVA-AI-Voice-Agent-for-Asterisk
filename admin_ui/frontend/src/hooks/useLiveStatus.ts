import { useCallback, useEffect, useMemo, useState } from 'react';
import { compareLiveObservations, agePipelineUsage } from '../utils/liveStatus';
import { useAuth } from '../auth/AuthContext';

export interface LiveStatusComponent {
    state: 'ready' | 'degraded' | 'error' | 'unreachable' | 'unknown' | string;
    freshness: 'fresh' | 'stale' | 'expired' | string;
    summary: string;
    source: string;
    updated_at: string;
    age_seconds?: number;
    details: Record<string, any>;
    metrics: Record<string, any>;
    warnings: string[];
    errors: string[];
}

export interface LiveStatusSnapshot {
    version: number;
    event_id: number;
    observation_cadence_seconds?: number;
    generated_at: string;
    clock_id?: string;
    generated_monotonic_ms?: number;
    observed_at_monotonic_ms?: number;
    summary: {
        state: 'ready' | 'degraded' | 'error' | 'unknown' | string;
        component_count: number;
    };
    components: Record<string, LiveStatusComponent>;
    ai_engine?: LiveStatusComponent;
    local_ai_server?: LiveStatusComponent;
    sessions?: LiveStatusComponent;
    directories?: LiveStatusComponent;
    platform?: LiveStatusComponent;
    asterisk?: LiveStatusComponent;
    metrics?: LiveStatusComponent;
}

export interface LiveStatusState {
    snapshot: LiveStatusSnapshot | null;
    loading: boolean;
    connected: boolean;
    mode: 'idle' | 'stream' | 'poll';
    error: string | null;
    isStale: boolean;
}

function staleAfterMs(snapshot: LiveStatusSnapshot): number {
    const cadence = snapshot.observation_cadence_seconds;
    return typeof cadence === 'number' && Number.isFinite(cadence) && cadence > 0
        ? Math.max(15_000, cadence * 2_500) : 15_000;
}

/** The HTTP request began before its snapshot was generated. Compare elapsed
 * durations on each side of the stream, never browser and server wall clocks. */
export function streamDeliveryAge(reference: LiveStatusSnapshot, frame: LiveStatusSnapshot, elapsedMs: number): number {
    if (reference.clock_id && frame.clock_id && reference.clock_id !== frame.clock_id) return Infinity;
    const monotonic = reference.clock_id && reference.clock_id === frame.clock_id &&
        Number.isFinite(reference.generated_monotonic_ms) && Number.isFinite(frame.generated_monotonic_ms);
    const serverElapsed = monotonic
        ? frame.generated_monotonic_ms! - reference.generated_monotonic_ms!
        : Date.parse(frame.generated_at) - Date.parse(reference.generated_at);
    if (!Number.isFinite(serverElapsed) || serverElapsed < 0) return Infinity;
    return Math.max(0, elapsedMs - serverElapsed);
}

/** Age observations locally even when a connected stream sends no new frames. */
export function ageLiveSnapshot(snapshot: LiveStatusSnapshot, elapsedMs: number, usageElapsedMs = elapsedMs): LiveStatusSnapshot {
    const staleMs = staleAfterMs(snapshot);
    const components = Object.fromEntries(Object.entries(snapshot.components).map(([key, value]) => {
        const age = Math.max(0, Number.isFinite(value.age_seconds) ? value.age_seconds! : 0) + Math.max(0, elapsedMs) / 1000;
        const freshness = age * 1000 >= staleMs * 3 ? 'expired' : age * 1000 >= staleMs && value.freshness === 'fresh' ? 'stale' : value.freshness;
        return [key, {...value, details: agePipelineUsage(value.details || {}, usageElapsedMs), age_seconds: age, freshness}];
    }));
    return {...snapshot, ...components, components};
}

interface SseMessage {
    id?: string;
    event: string;
    data: string;
}

const SNAPSHOT_URL = '/api/system/live-status';
const STREAM_URL = '/api/system/live-status/stream';

const authHeaders = (token: string | null): HeadersInit =>
    token ? { Authorization: `Bearer ${token}` } : {};

export const parseSseMessages = (buffer: string): { messages: SseMessage[]; rest: string } => {
    const frames = buffer.split(/\r?\n\r?\n/);
    const rest = frames.pop() ?? '';
    const messages = frames
        .map(frame => {
            const message: SseMessage = { event: 'message', data: '' };
            const dataLines: string[] = [];
            for (const rawLine of frame.split(/\r?\n/)) {
                if (!rawLine || rawLine.startsWith(':')) continue;
                const colon = rawLine.indexOf(':');
                const field = colon >= 0 ? rawLine.slice(0, colon) : rawLine;
                const rawValue = colon >= 0 ? rawLine.slice(colon + 1) : '';
                const value = rawValue.startsWith(' ') ? rawValue.slice(1) : rawValue;
                if (field === 'id') message.id = value;
                if (field === 'event') message.event = value || 'message';
                if (field === 'data') dataLines.push(value);
            }
            message.data = dataLines.join('\n');
            return message.data ? message : null;
        })
        .filter((message): message is SseMessage => message != null);
    return { messages, rest };
};

export const useLiveStatus = (pollIntervalMs = 5000): LiveStatusState => {
    const { token } = useAuth();
    const [snapshot, setSnapshot] = useState<LiveStatusSnapshot | null>(null);
    const [loading, setLoading] = useState(true);
    const [connected, setConnected] = useState(false);
    const [mode, setMode] = useState<LiveStatusState['mode']>('idle');
    const [error, setError] = useState<string | null>(null);
    const [receivedAt, setReceivedAt] = useState<number | null>(null);
    const [snapshotToken, setSnapshotToken] = useState<string | null>(null);
    const [clock, setClock] = useState(() => performance.now());
    const [readFailed, setReadFailed] = useState(false);

    const fetchSnapshot = useCallback(async (signal: AbortSignal): Promise<{snapshot: LiveStatusSnapshot; started: number}> => {
        const started = performance.now();
        const request = new AbortController();
        const abort = () => request.abort();
        signal.addEventListener('abort', abort, {once: true});
        let timeout: ReturnType<typeof setTimeout> | undefined;
        try {
            return await Promise.race([
                (async () => {
                    const response = await fetch(SNAPSHOT_URL, {headers: authHeaders(token), signal: request.signal});
                    if (!response.ok) throw new Error(`live-status snapshot failed: HTTP ${response.status}`);
                    const data = await response.json();
                    if (!data?.components || typeof data.components !== 'object' || Array.isArray(data.components) ||
                            Object.values(data.components).some(value => !value || typeof value !== 'object' || Array.isArray(value)))
                        throw new Error('Invalid live-status observation');
                    return {snapshot: ageLiveSnapshot(data, 0, performance.now() - started), started};
                })(),
                new Promise<never>((_, reject) => {
                    timeout = setTimeout(() => {
                        reject(new Error('Live status read timed out. Retrying.'));
                        request.abort();
                    }, 10_000);
                }),
            ]);
        } catch (err) {
            if (!signal.aborted) setReadFailed(true);
            throw err;
        } finally {
            clearTimeout(timeout);
            signal.removeEventListener('abort', abort);
        }
    }, [token]);

    useEffect(() => {
        const controller = new AbortController();
        let pollTimer: ReturnType<typeof setTimeout> | null = null;
        let stopped = false;
        let acceptedSnapshot: LiveStatusSnapshot | null = null;
        let streamReader: ReadableStreamDefaultReader<Uint8Array> | null = null;
        let lastSnapshotAt = performance.now();
        let expiresAfterMs = 45_000;
        let requestInFlight = false;
        let hubMismatch = false;
        let watchdog: ReturnType<typeof setInterval> | null = null;
        setSnapshot(null);
        setReceivedAt(null);
        setSnapshotToken(token);
        setError(null);
        setLoading(Boolean(token));
        setConnected(false);
        setMode('idle');
        if (!token) return;
        const tick = () => {
            if (document.hidden) return;
            const now = performance.now();
            setClock(now);
            // A silent stream must eventually reconnect; heartbeat comments do
            // not make an old session observation fresh.
            if (streamReader && now - lastSnapshotAt >= expiresAfterMs) {
                const reader = streamReader;
                streamReader = null;
                void reader.cancel().catch(() => {});
            }
        };
        const stopClock = () => {
            if (watchdog !== null) clearInterval(watchdog);
            watchdog = null;
        };
        const startClock = () => {
            stopClock();
            if (!document.hidden) watchdog = setInterval(tick, 1000);
        };
        startClock();

        const applySnapshot = (next: LiveStatusSnapshot, usageElapsedMs = 0) => {
            if (stopped || controller.signal.aborted) return;
            if (!next || typeof next.components !== 'object' || next.components === null || Array.isArray(next.components) ||
                Object.values(next.components).some(value => !value || typeof value !== 'object' || Array.isArray(value))) {
                setReadFailed(true);
                throw new Error('Invalid live-status observation');
            }
            const observed = {...ageLiveSnapshot(next, 0, usageElapsedMs), observed_at_monotonic_ms: performance.now()};
            if (acceptedSnapshot && compareLiveObservations(observed, acceptedSnapshot) < 0) return;
            acceptedSnapshot = observed;
            lastSnapshotAt = observed.observed_at_monotonic_ms;
            expiresAfterMs = staleAfterMs(next) * 3;
            setReceivedAt(lastSnapshotAt);
            setClock(lastSnapshotAt);
            setSnapshotToken(token);
            setReadFailed(false);
            setSnapshot(observed);
            setError(null);
            setLoading(false);
        };

        const clearPollTimer = () => {
            if (pollTimer) {
                clearTimeout(pollTimer);
                pollTimer = null;
            }
        };

        const schedulePoll = () => {
            clearPollTimer();
            if (stopped || document.hidden) return;
            pollTimer = setTimeout(pollOnce, Math.max(hubMismatch ? 1000 : 0, pollIntervalMs));
        };

        const openStream = async (reference: LiveStatusSnapshot, requestStarted: number) => {
            if (stopped || controller.signal.aborted) return;
            const connection = new AbortController();
            const abort = () => connection.abort();
            controller.signal.addEventListener('abort', abort, {once: true});
            let timeout: ReturnType<typeof setTimeout> | undefined;
            let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
            try {
                const stream = await Promise.race([
                    fetch(STREAM_URL, {headers: authHeaders(token), signal: connection.signal}),
                    new Promise<never>((_, reject) => {
                        timeout = setTimeout(() => {
                            reject(new Error('Live status stream timed out. Retrying.'));
                            connection.abort();
                        }, 10_000);
                    }),
                ]);
                clearTimeout(timeout);
                if (stopped) return;
                if (!stream.ok || !stream.body) throw new Error(`live-status stream failed: HTTP ${stream.status}`);
                setMode('stream');
                setConnected(true);
                reader = stream.body.getReader();
                streamReader = reader;
                const decoder = new TextDecoder();
                let buffer = '';
                while (!stopped) {
                    const {value, done} = await reader.read();
                    if (done) throw new Error('live-status stream closed');
                    buffer += decoder.decode(value, {stream: true});
                    if (buffer.length > 2_000_000) throw new Error('Live status message is too large');
                    const parsed = parseSseMessages(buffer);
                    buffer = parsed.rest;
                    for (const message of parsed.messages) {
                        if (message.event === 'snapshot') {
                            try {
                                const frame: LiveStatusSnapshot = JSON.parse(message.data);
                                if (reference.clock_id && frame.clock_id && reference.clock_id !== frame.clock_id) {
                                    // Neither proof nor event ordering survives a hub replacement.
                                    // Re-anchor via bounded HTTP retry, not an immediate reopen loop
                                    // (HTTP and SSE may repeatedly land on different workers).
                                    setSnapshot(current => current ? ageLiveSnapshot(current, 0, Infinity) : null);
                                    acceptedSnapshot = null;
                                    hubMismatch = true;
                                    throw new Error('Live status hub changed; refreshing timing reference');
                                }
                                const delay = streamDeliveryAge(reference, frame, performance.now() - requestStarted);
                                applySnapshot(frame, delay);
                            } catch {
                                if (!stopped && !controller.signal.aborted) setReadFailed(true);
                                throw new Error('Invalid live-status observation');
                            }
                        }
                    }
                }
            } finally {
                clearTimeout(timeout);
                connection.abort();
                controller.signal.removeEventListener('abort', abort);
                if (streamReader === reader) streamReader = null;
                if (reader) void reader.cancel().catch(() => {});
            }
        };

        const pollOnce = async () => {
            if (stopped || document.hidden || requestInFlight) return;
            requestInFlight = true;
            setMode('poll');
            setConnected(false);
            try {
                const {snapshot, started} = await fetchSnapshot(controller.signal);
                applySnapshot(snapshot);
                await openStream(snapshot, started);
            } catch (err: any) {
                if (controller.signal.aborted || stopped) return;
                setError(err?.message || 'live-status snapshot failed');
                setLoading(false);
                setConnected(false);
                setMode('poll');
                schedulePoll();
            } finally {
                requestInFlight = false;
            }
        };

        const start = async () => {
            requestInFlight = true;
            try {
                const {snapshot, started} = await fetchSnapshot(controller.signal);
                applySnapshot(snapshot);
                await openStream(snapshot, started);
            } catch (err: any) {
                if (controller.signal.aborted || stopped) return;
                setError(err?.message || 'live-status stream failed');
                setLoading(false);
                setConnected(false);
                setMode('poll');
                schedulePoll();
            } finally {
                requestInFlight = false;
            }
        };
        const onVisibility = () => {
            if (document.hidden) {
                stopClock();
                clearPollTimer();
            } else {
                tick();
                startClock();
                if (!streamReader && !requestInFlight) void pollOnce();
            }
        };
        document.addEventListener('visibilitychange', onVisibility);
        start();

        return () => {
            stopped = true;
            controller.abort();
            streamReader?.cancel().catch(() => {});
            clearPollTimer();
            stopClock();
            document.removeEventListener('visibilitychange', onVisibility);
        };
    }, [fetchSnapshot, pollIntervalMs, token]);

    // Expire the bounded usage proof at its own deadline, even between normal clock ticks.
    useEffect(() => {
        if (snapshotToken !== token || receivedAt === null) return;
        const ttl = snapshot?.components?.local_ai_server?.details?.pipeline_llm?.usage_valid_for_ms;
        if (typeof ttl !== 'number' || !Number.isFinite(ttl) || ttl <= 0) return;
        let timer: ReturnType<typeof setTimeout>;
        const expire = () => {
            const now = performance.now();
            setClock(now);
            const remaining = receivedAt + ttl - now;
            // Browsers may wake early: keep the deadline armed until it passes.
            if (remaining > 0) timer = setTimeout(expire, Math.max(1, remaining));
        };
        timer = setTimeout(expire, Math.max(0, receivedAt + ttl - performance.now()));
        return () => clearTimeout(timer);
    }, [snapshot, snapshotToken, token, receivedAt]);

    const current = snapshotToken === token ? snapshot : null;
    const elapsed = receivedAt === null ? Infinity : Math.max(0, clock - receivedAt);
    const agedSnapshot = useMemo(() => current ? ageLiveSnapshot(current, elapsed) : null, [current, elapsed]);
    const isStale = !current || elapsed >= staleAfterMs(current) || readFailed;
    return useMemo(() => ({snapshot: agedSnapshot, loading, connected, mode, error, isStale}),
        [agedSnapshot, loading, connected, mode, error, isStale]);
};
