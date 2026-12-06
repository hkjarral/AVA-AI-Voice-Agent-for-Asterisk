// @vitest-environment jsdom
import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useLiveTranscript } from './useLiveTranscript';
import type { LiveTranscriptData, LiveTranscriptMessage } from '../api/liveTranscript';
const auth = vi.hoisted(() => ({
    token: 'test-token' as string | null,
    user: { username: 'operator' },
    capabilities: ['calls.content'],
    isAuthenticated: true,
    loading: false,
}));
vi.mock('../auth/AuthContext', () => ({ useAuth: () => auth }));
const reference = 'aabbccddeeff0011',
    second = '1122334455667788';
const message = (
    id = 1,
    seq = id,
    rev = 1,
    text = 'A fictional utterance.'
): LiveTranscriptMessage => ({
    id,
    seq,
    rev,
    text,
    role: 'caller',
    at: '2026-01-01T00:00:01Z',
    final: true,
    corrected: rev > 1,
    interrupted: false,
});
const payload = (patch: Partial<LiveTranscriptData> = {}): LiveTranscriptData => ({
    reference,
    state: 'live',
    agent_slug: 'sample-agent',
    effective_route: {
        kind: 'provider',
        provider_instance: 'sample',
        provider_kind: 'sample',
        pipeline_name: null,
        components: {},
        mode: 'full_agent',
    },
    started_at: '2026-01-01T00:00:00Z',
    observed_at: '2026-01-01T00:01:00Z',
    capability: 'finals',
    history_stored: false,
    history_record_id: null,
    cursor: 1,
    reset: false,
    truncated: false,
    messages: [message()],
    ...patch,
});
const response = (data = payload()) => new Response(JSON.stringify(data));
const tick = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));
const deferred = <T>() => {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>(r => {
        resolve = r;
    });
    return { promise, resolve };
};
let visible = true;
beforeEach(() => {
    vi.useFakeTimers();
    visible = true;
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() =>
        visible ? 'visible' : 'hidden'
    );
});
afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    Object.assign(auth, {
        token: 'test-token',
        user: { username: 'operator' },
        capabilities: ['calls.content'],
        isAuthenticated: true,
        loading: false,
    });
});
describe('useLiveTranscript lifecycle', () => {
    it('polls at one Hz using the cursor and keeps corrections in place', async () => {
        const fetcher = vi
            .fn()
            .mockResolvedValueOnce(
                response(payload({ messages: [message(), message(2)], cursor: 2 }))
            )
            .mockResolvedValueOnce(
                response(
                    payload({
                        messages: [message(1, 3, 2, 'Edited fictional utterance.')],
                        cursor: 3,
                    })
                )
            )
            .mockResolvedValue(
                response(payload({ messages: [message(1, 2, 1, 'Obsolete text.')], cursor: 3 }))
            );
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        expect(result.current.messages.map(m => m.id)).toEqual([1, 2]);
        await tick(999);
        expect(fetcher).toHaveBeenCalledTimes(1);
        await tick(1);
        expect(fetcher.mock.calls[1][0]).toContain('after=2');
        expect(result.current.messages.map(m => m.text)).toEqual([
            'Edited fictional utterance.',
            'A fictional utterance.',
        ]);
        await tick(1000);
        expect(result.current.messages[0].rev).toBe(2);
    });
    it.each([false, true])(
        'preserves utterance chronology in corrected backfill (reset=%s)',
        async reset => {
            const offset = reset ? 1 : 0;
            const correctedBackfill = payload({
                cursor: offset + 4,
                reset,
                messages: [
                    message(offset + 1, offset + 1),
                    message(offset + 3, offset + 3),
                    message(offset + 2, offset + 4, 2, 'A corrected fictional reply.'),
                ],
            });
            const fetcher = vi.fn();
            if (reset) fetcher.mockResolvedValueOnce(response());
            fetcher.mockResolvedValueOnce(response(correctedBackfill));
            vi.stubGlobal('fetch', fetcher);
            const { result } = renderHook(() => useLiveTranscript(reference));
            await tick();
            if (reset) await tick(1000);
            expect(result.current.messages.map(entry => entry.id)).toEqual([
                offset + 1,
                offset + 2,
                offset + 3,
            ]);
            expect(result.current.messages[1]).toMatchObject({
                rev: 2,
                text: 'A corrected fictional reply.',
            });
            expect(result.current.data?.cursor).toBe(offset + 4);
        }
    );
    it('replaces on reset and ignores a regressing response cursor', async () => {
        vi.stubGlobal(
            'fetch',
            vi
                .fn()
                .mockResolvedValueOnce(response())
                .mockResolvedValueOnce(
                    response(payload({ cursor: 4, reset: true, messages: [message(4)] }))
                )
                .mockResolvedValue(response(payload({ cursor: 1, messages: [message()] })))
        );
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        await tick(1000);
        expect(result.current.messages.map(m => m.id)).toEqual([4]);
        await tick(1000);
        expect(result.current.messages.map(m => m.id)).toEqual([4]);
    });
    it.each(['reference', 'close', 'logout', 'token', 'principal', 'grant'] as const)(
        'clears protected text and ignores late responses on %s',
        async change => {
            const late = deferred<Response>();
            const fetcher = vi
                .fn()
                .mockResolvedValueOnce(response())
                .mockReturnValueOnce(late.promise)
                .mockReturnValue(new Promise(() => {}));
            vi.stubGlobal('fetch', fetcher);
            const { result, rerender } = renderHook(({ r }) => useLiveTranscript(r), {
                initialProps: { r: reference as string | null },
            });
            await tick();
            await tick(1000);
            const signal = fetcher.mock.calls[1][1].signal as AbortSignal;
            let r: string | null = reference;
            if (change === 'reference') r = second;
            if (change === 'close') r = null;
            if (change === 'logout') {
                auth.token = null;
                auth.user = null as never;
                auth.isAuthenticated = false;
            }
            if (change === 'token') auth.token = 'replacement';
            if (change === 'principal') auth.user = { username: 'another' };
            if (change === 'grant') auth.capabilities = [];
            rerender({ r });
            expect(result.current.messages).toEqual([]);
            expect(result.current.data).toBeNull();
            expect(signal.aborted).toBe(true);
            await act(async () =>
                late.resolve(response(payload({ messages: [message(2)], cursor: 2 })))
            );
            expect(result.current.messages).toEqual([]);
        }
    );
    it('does not overlap reads, bounds a hung fetch and aborts on unmount', async () => {
        const fetcher = vi.fn().mockReturnValue(new Promise(() => {}));
        vi.stubGlobal('fetch', fetcher);
        const { result, unmount } = renderHook(() => useLiveTranscript(reference));
        await tick(3000);
        expect(fetcher).toHaveBeenCalledTimes(1);
        await tick(2000);
        expect((fetcher.mock.calls[0][1].signal as AbortSignal).aborted).toBe(true);
        expect(result.current.state).toBe('unavailable');
        unmount();
        expect(vi.getTimerCount()).toBe(0);
    });
    it('aborts and pauses while hidden and resumes without accepting the abandoned response', async () => {
        const late = deferred<Response>();
        const fetcher = vi.fn().mockReturnValueOnce(late.promise).mockResolvedValue(response());
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        visible = false;
        act(() => document.dispatchEvent(new Event('visibilitychange')));
        expect(fetcher.mock.calls[0][1].signal.aborted).toBe(true);
        await tick(20000);
        expect(fetcher).toHaveBeenCalledTimes(1);
        await act(async () =>
            late.resolve(response(payload({ messages: [message(2)], cursor: 2 })))
        );
        expect(result.current.messages).toEqual([]);
        visible = true;
        act(() => document.dispatchEvent(new Event('visibilitychange')));
        await tick();
        expect(fetcher).toHaveBeenCalledTimes(2);
        expect(result.current.messages[0].id).toBe(1);
    });
    it.each([401, 403, 404])(
        'clears selected text and all polling work on %s, ignoring an abandoned completion',
        async status => {
            const abandoned = deferred<Response>();
            const terminal = deferred<Response>();
            const fetcher = vi
                .fn()
                .mockResolvedValueOnce(response())
                .mockReturnValueOnce(abandoned.promise)
                .mockReturnValueOnce(terminal.promise);
            vi.stubGlobal('fetch', fetcher);
            const { result, unmount } = renderHook(() => useLiveTranscript(reference));
            await tick();
            expect(result.current.messages).toHaveLength(1);
            expect(result.current.data?.reference).toBe(reference);
            await tick(1000);
            const abandonedSignal = fetcher.mock.calls[1][1].signal as AbortSignal;
            visible = false;
            act(() => document.dispatchEvent(new Event('visibilitychange')));
            expect(abandonedSignal.aborted).toBe(true);
            visible = true;
            act(() => document.dispatchEvent(new Event('visibilitychange')));
            const terminalSignal = fetcher.mock.calls[2][1].signal as AbortSignal;
            expect(terminalSignal.aborted).toBe(false);
            await act(async () => terminal.resolve(new Response('{}', { status })));
            expect(result.current.state).toBe(status === 404 ? 'expired' : 'no-access');
            expect(result.current.messages).toEqual([]);
            expect(result.current.data).toBeNull();
            expect(result.current.lastSuccessAt).toBeNull();
            expect(vi.getTimerCount()).toBe(0);
            await act(async () =>
                abandoned.resolve(
                    response(
                        payload({
                            cursor: 2,
                            messages: [message(2, 2, 1, 'An obsolete fictional reply.')],
                        })
                    )
                )
            );
            expect(result.current.state).toBe(status === 404 ? 'expired' : 'no-access');
            expect(result.current.messages).toEqual([]);
            expect(result.current.data).toBeNull();
            visible = false;
            act(() => document.dispatchEvent(new Event('visibilitychange')));
            visible = true;
            act(() => document.dispatchEvent(new Event('visibilitychange')));
            await tick(10000);
            expect(fetcher).toHaveBeenCalledTimes(3);
            expect(vi.getTimerCount()).toBe(0);
            unmount();
            expect(vi.getTimerCount()).toBe(0);
        }
    );
    it('performs six five-second 503 retries then stays unavailable', async () => {
        const fetcher = vi.fn().mockResolvedValue(new Response('{}', { status: 503 }));
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        expect(result.current.state).toBe('unavailable');
        await tick(29999);
        expect(fetcher).toHaveBeenCalledTimes(6);
        await tick(1);
        expect(fetcher).toHaveBeenCalledTimes(7);
        await tick(60000);
        expect(fetcher).toHaveBeenCalledTimes(7);
    });
    it('honors 429 Retry-After with no tight loop and marks old observations stale', async () => {
        const fetcher = vi
            .fn()
            .mockResolvedValueOnce(response())
            .mockResolvedValue(
                new Response('{}', { status: 429, headers: { 'Retry-After': '10' } })
            );
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        await tick(5000);
        expect(result.current.state).toBe('stale');
        expect(fetcher).toHaveBeenCalledTimes(2);
        await tick(5999);
        expect(fetcher).toHaveBeenCalledTimes(2);
        await tick(1);
        expect(fetcher).toHaveBeenCalledTimes(3);
    });
    it('ages retained text stale after a silent failed request, and recovers on success', async () => {
        const fetcher = vi
            .fn()
            .mockResolvedValueOnce(response())
            .mockReturnValueOnce(new Promise(() => {}))
            .mockResolvedValue(response());
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        await tick(4999);
        expect(result.current.state).toBe('live');
        await tick(1);
        expect(result.current.state).toBe('stale');
        expect(result.current.messages).toHaveLength(1);
        await tick(5000);
        expect(result.current.state).toBe('live');
    });
    it('keeps polling ended calls for late flush and history availability until expiry', async () => {
        const fetcher = vi
            .fn()
            .mockResolvedValueOnce(response(payload({ state: 'ended' })))
            .mockResolvedValueOnce(
                response(
                    payload({
                        state: 'ended',
                        cursor: 2,
                        messages: [message(2)],
                        history_record_id: 'sample-history',
                    })
                )
            )
            .mockResolvedValue(new Response('{}', { status: 404 }));
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        expect(result.current.state).toBe('ended');
        await tick(1000);
        expect(result.current.messages).toHaveLength(2);
        expect(result.current.data?.history_record_id).toBe('sample-history');
        await tick(1000);
        expect(result.current.state).toBe('expired');
    });
    it('bounds retained UTF-8 payload and exposes truncation across successive deltas', async () => {
        let seq = 0;
        const fetcher = vi.fn().mockImplementation(() => {
            seq++;
            return Promise.resolve(
                response(
                    payload({ cursor: seq, messages: [message(seq, seq, 1, 'é'.repeat(30000))] })
                )
            );
        });
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        await tick(4000);
        expect(result.current.messages.map(m => m.id)).toEqual([2, 3, 4, 5]);
        expect(result.current.data?.truncated).toBe(true);
        const bytes = new TextEncoder().encode(JSON.stringify(result.current.messages)).byteLength;
        expect(bytes).toBeLessThanOrEqual(262144);
    });
    it('evicts oldest retained entries when a correction grows past the byte cap', async () => {
        let seq = 0;
        const fetcher = vi.fn().mockImplementation(() => {
            seq++;
            const entry =
                seq === 6
                    ? message(4, 6, 2, 'x'.repeat(64800))
                    : message(seq, seq, 1, 'x'.repeat(seq === 5 ? 5000 : 64000));
            return Promise.resolve(response(payload({ cursor: seq, messages: [entry] })));
        });
        vi.stubGlobal('fetch', fetcher);
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        await tick(4000);
        expect(result.current.messages).toHaveLength(5);
        expect(result.current.data?.truncated).toBe(false);
        await tick(1000);
        expect(result.current.messages.map(m => m.id)).toEqual([2, 3, 4, 5]);
        expect(result.current.messages[2].rev).toBe(2);
        expect(result.current.data?.truncated).toBe(true);
    });
    it('does not read storage or fetch without the content grant, identity, token or reference', async () => {
        const read = vi.spyOn(Storage.prototype, 'getItem'),
            write = vi.spyOn(Storage.prototype, 'setItem');
        const fetcher = vi.fn();
        vi.stubGlobal('fetch', fetcher);
        auth.capabilities = [];
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick(10000);
        expect(result.current.state).toBe('no-access');
        expect(fetcher).not.toHaveBeenCalled();
        expect(read).not.toHaveBeenCalled();
        expect(write).not.toHaveBeenCalled();
    });
    it('surfaces honest waiting and none metadata without fabricating messages', async () => {
        vi.stubGlobal(
            'fetch',
            vi
                .fn()
                .mockResolvedValue(
                    response(
                        payload({ state: 'waiting', capability: 'none', cursor: 0, messages: [] })
                    )
                )
        );
        const { result } = renderHook(() => useLiveTranscript(reference));
        await tick();
        expect(result.current.state).toBe('waiting');
        expect(result.current.data?.capability).toBe('none');
        expect(result.current.messages).toEqual([]);
    });
});
