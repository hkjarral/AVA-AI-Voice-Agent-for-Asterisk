import { useEffect, useRef, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import {
    getLiveTranscript,
    LiveTranscriptError,
    type LiveTranscriptData,
    type LiveTranscriptMessage,
} from '../api/liveTranscript';

export type LiveTranscriptState =
    'waiting' | 'live' | 'stale' | 'ended' | 'expired' | 'unavailable' | 'no-access';
export type LiveTranscriptResult = {
    state: LiveTranscriptState;
    messages: LiveTranscriptMessage[];
    data: LiveTranscriptData | null;
    lastSuccessAt: number | null;
};
const empty = (state: LiveTranscriptState = 'waiting'): LiveTranscriptResult => ({
    state,
    messages: [],
    data: null,
    lastSuccessAt: null,
});
const REQUEST_TIMEOUT_MS = 4000;

function merge(previous: LiveTranscriptMessage[], incoming: LiveTranscriptMessage[]) {
    const result = [...previous];
    const positions = new Map(result.map((entry, index) => [entry.id, index]));
    for (const entry of [...incoming].sort((a, b) => a.seq - b.seq)) {
        const index = positions.get(entry.id);
        if (index === undefined) {
            positions.set(entry.id, result.length);
            result.push(entry);
        } else if (entry.rev > result[index].rev && entry.seq > result[index].seq)
            result[index] = entry;
    }
    // Revisions advance seq, while stable ids preserve the original utterance
    // order even when a correction first arrives in a backfill or reset.
    result.sort((a, b) => a.id - b.id);
    // Count UTF-8 JSON payload bytes, including metadata and separators. A stream
    // of small deltas must not retain more content than the bounded engine log.
    const encoder = new TextEncoder();
    const sizes = result.map(entry => encoder.encode(JSON.stringify(entry)).byteLength + 1);
    let bytes = 1 + sizes.reduce((total, size) => total + size, 0);
    let start = 0;
    while (result.length - start > 500 || bytes > 262144) {
        bytes -= sizes[start++];
    }
    return { messages: result.slice(start), truncated: start > 0 };
}

export function useLiveTranscript(reference: string | null): LiveTranscriptResult {
    const { token, user, capabilities, isAuthenticated, loading } = useAuth();
    const allowed = Boolean(
        token && user && isAuthenticated && !loading && capabilities.includes('calls.content')
    );
    // Identity is part of the owner key even when a token is reused by a session.
    const owner = JSON.stringify([reference, token, user?.username, allowed]);
    const [snapshot, setSnapshot] = useState<{ owner: string; result: LiveTranscriptResult }>(
        () => ({ owner, result: empty(allowed ? 'waiting' : 'no-access') })
    );
    const generation = useRef(0);

    useEffect(() => {
        const current = ++generation.current;
        let disposed = false;
        let stopped = false;
        let cursor = 0;
        let failures = 0;
        let requestGeneration = 0;
        let nextAt = 0;
        let pollTimer: ReturnType<typeof setTimeout> | undefined;
        let staleTimer: ReturnType<typeof setTimeout> | undefined;
        let controller: AbortController | undefined;
        let currentResult = empty(allowed ? 'waiting' : 'no-access');
        const active = () => !disposed && generation.current === current;
        const publish = (result: LiveTranscriptResult) => {
            if (active()) {
                currentResult = result;
                setSnapshot({ owner, result });
            }
        };
        publish(currentResult);
        if (!reference || !allowed || !token)
            return () => {
                disposed = true;
                generation.current = current + 1;
            };

        const age = () => {
            if (staleTimer) clearTimeout(staleTimer);
            if (
                currentResult.lastSuccessAt !== null &&
                !stopped &&
                currentResult.state !== 'unavailable'
            ) {
                const remaining = currentResult.lastSuccessAt + 5000 - Date.now();
                if (remaining <= 0) publish({ ...currentResult, state: 'stale' });
                else staleTimer = setTimeout(age, remaining);
            }
        };
        const schedule = (delay: number) => {
            nextAt = Date.now() + delay;
            if (active() && !stopped && document.visibilityState === 'visible')
                pollTimer = setTimeout(poll, delay);
        };
        const poll = async () => {
            if (!active() || stopped || controller || document.visibilityState !== 'visible')
                return;
            const request = ++requestGeneration;
            const aborter = new AbortController();
            controller = aborter;
            let timeout: ReturnType<typeof setTimeout> | undefined;
            const aborted = new Promise<never>((_resolve, reject) => {
                aborter.signal.addEventListener(
                    'abort',
                    () => {
                        if (timeout) clearTimeout(timeout);
                        reject(new DOMException('Aborted', 'AbortError'));
                    },
                    { once: true }
                );
            });
            const timedOut = new Promise<never>((_resolve, reject) => {
                timeout = setTimeout(() => {
                    reject(new Error('Live transcript request timed out'));
                    aborter.abort();
                }, REQUEST_TIMEOUT_MS);
            });
            let delay = 1000;
            try {
                const data = await Promise.race([
                    getLiveTranscript(reference, cursor, { token, signal: aborter.signal }),
                    aborted,
                    timedOut,
                ]);
                if (!active() || requestGeneration !== request) return;
                if (data.cursor < cursor) return;
                cursor = data.cursor;
                failures = 0;
                const merged = merge(data.reset ? [] : currentResult.messages, data.messages);
                publish({
                    state: data.state,
                    messages: merged.messages,
                    data: {
                        ...data,
                        truncated:
                            data.truncated ||
                            merged.truncated ||
                            Boolean(currentResult.data?.truncated),
                    },
                    lastSuccessAt: Date.now(),
                });
                age();
            } catch (error) {
                if (!active() || requestGeneration !== request) return;
                if (
                    error instanceof LiveTranscriptError &&
                    [401, 403, 404].includes(error.status)
                ) {
                    stopped = true;
                    if (staleTimer) clearTimeout(staleTimer);
                    staleTimer = undefined;
                    publish(empty(error.status === 404 ? 'expired' : 'no-access'));
                } else if (error instanceof LiveTranscriptError && error.status === 429) {
                    delay = Math.max(1000, error.retryAfterMs);
                    age();
                } else {
                    failures++;
                    delay = 5000;
                    if (
                        (error instanceof LiveTranscriptError && error.status === 503) ||
                        currentResult.lastSuccessAt === null
                    ) {
                        publish({ ...currentResult, state: 'unavailable' });
                    } else {
                        age();
                    }
                    if (failures > 6) stopped = true;
                }
            } finally {
                if (timeout) clearTimeout(timeout);
                if (requestGeneration === request) {
                    controller = undefined;
                    if (active() && !stopped) schedule(delay);
                }
            }
        };
        const visibility = () => {
            if (pollTimer) clearTimeout(pollTimer);
            if (document.visibilityState !== 'visible') {
                requestGeneration++;
                controller?.abort();
                controller = undefined;
            } else if (!stopped) {
                age();
                if (Date.now() < nextAt) pollTimer = setTimeout(poll, nextAt - Date.now());
                else void poll();
            }
        };
        document.addEventListener('visibilitychange', visibility);
        void poll();
        return () => {
            disposed = true;
            generation.current = current + 1;
            requestGeneration++;
            controller?.abort();
            if (pollTimer) clearTimeout(pollTimer);
            if (staleTimer) clearTimeout(staleTimer);
            document.removeEventListener('visibilitychange', visibility);
        };
    }, [owner, reference, token, allowed]);

    // Gate during render: a replacement reference or identity cannot paint old text
    // while React is waiting to run effect cleanup.
    return snapshot.owner === owner ? snapshot.result : empty(allowed ? 'waiting' : 'no-access');
}
