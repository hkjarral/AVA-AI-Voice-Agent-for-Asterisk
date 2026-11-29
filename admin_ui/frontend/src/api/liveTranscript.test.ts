import { afterEach, describe, expect, it, vi } from 'vitest';
import { getLiveTranscript, LiveTranscriptError, parseLiveTranscript } from './liveTranscript';
import { createLiveTranscriptMock, LIVE_TRANSCRIPT_MOCK_REFERENCES } from './liveTranscript.mock';

const reference = 'aabbccddeeff0011';
export const payload = () => ({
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
    messages: [
        {
            id: 1,
            seq: 1,
            rev: 1,
            role: 'caller',
            text: 'Please help with a task.',
            at: '2026-01-01T00:00:01Z',
            final: true,
            corrected: false,
            interrupted: false,
        },
    ],
});
afterEach(() => vi.unstubAllGlobals());
describe('live transcript transport', () => {
    it('uses the relative endpoint, captured bearer token, cancellation and no-store', async () => {
        const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(payload())));
        vi.stubGlobal('fetch', fetcher);
        const controller = new AbortController();
        expect(
            await getLiveTranscript(reference, 0, {
                token: 'captured-token',
                signal: controller.signal,
            })
        ).toEqual(payload());
        expect(fetcher).toHaveBeenCalledWith('/api/calls/live/' + reference + '?after=0', {
            headers: { Authorization: 'Bearer captured-token' },
            cache: 'no-store',
            signal: controller.signal,
        });
    });
    it.each([
        ['wrong reference', { reference: '1122334455667788' }],
        ['unknown capability', { capability: 'guessed' }],
        ['array capability', { capability: ['finals'] }],
        ['array state', { state: ['live'] }],
        ['array role', { messages: [{ ...payload().messages[0], role: ['caller'] }] }],
        ['bad cursor', { cursor: -1 }],
        ['bad history flag', { history_stored: 'false' }],
        ['missing field', { history_record_id: undefined }],
        ['bad message', { messages: [{ ...payload().messages[0], role: 'system' }] }],
        ['bad timestamp', { observed_at: 'yesterday' }],
    ])('rejects %s without exposing the payload', async (_label, patch) => {
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...payload(), ...patch })))
        );
        await expect(getLiveTranscript(reference, 0, { token: 'token' })).rejects.toThrow(
            'Invalid live transcript response'
        );
    });
    it('accepts nullable public route components for unresolved routes', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(
                new Response(
                    JSON.stringify({
                        ...payload(),
                        effective_route: {
                            ...payload().effective_route,
                            kind: 'unresolved',
                            mode: 'unresolved',
                            components: { stt: null, llm: null, tts: null },
                        },
                    })
                )
            )
        );
        expect(
            (await getLiveTranscript(reference, 0, { token: 'token' })).effective_route.components
                .stt
        ).toBeNull();
    });
    it('rejects responses larger than the public body cap', async () => {
        vi.stubGlobal(
            'fetch',
            vi.fn().mockResolvedValue(
                new Response(
                    JSON.stringify({
                        ...payload(),
                        messages: [{ ...payload().messages[0], text: 'x'.repeat(65536) }],
                    })
                )
            )
        );
        await expect(getLiveTranscript(reference, 0, { token: 'token' })).rejects.toThrow(
            'Invalid live transcript response'
        );
    });
    it('projects allowlisted fields and leaves transcript text plain', async () => {
        const body = {
            ...payload(),
            private_field: 'discard',
            messages: [
                { ...payload().messages[0], text: '<b>Plain text</b>', private_field: 'discard' },
            ],
        };
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify(body))));
        const data = await getLiveTranscript(reference, 0, { token: 'token' });
        expect(data).not.toHaveProperty('private_field');
        expect(data.messages[0]).not.toHaveProperty('private_field');
        expect(data.messages[0].text).toBe('<b>Plain text</b>');
    });
    it.each([401, 403, 404, 503])('returns a typed status error for %s', async status => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status })));
        await expect(getLiveTranscript(reference, 0, { token: 'token' })).rejects.toMatchObject({
            status,
        });
    });
    it('carries Retry-After seconds and HTTP dates with a one-second floor', async () => {
        for (const retry of ['0', '3', new Date(Date.now() + 10000).toUTCString()]) {
            vi.stubGlobal(
                'fetch',
                vi
                    .fn()
                    .mockResolvedValue(
                        new Response('{}', { status: 429, headers: { 'Retry-After': retry } })
                    )
            );
            try {
                await getLiveTranscript(reference, 0, { token: 'token' });
                expect.unreachable();
            } catch (error) {
                expect(error).toBeInstanceOf(LiveTranscriptError);
                expect((error as LiveTranscriptError).retryAfterMs).toBeGreaterThanOrEqual(1000);
            }
        }
    });
    it('rejects invalid references and cursors before any request', async () => {
        const fetcher = vi.fn();
        vi.stubGlobal('fetch', fetcher);
        await expect(getLiveTranscript('../private', 0, { token: 'token' })).rejects.toThrow();
        await expect(getLiveTranscript(reference, -1, { token: 'token' })).rejects.toThrow();
        expect(fetcher).not.toHaveBeenCalled();
    });
    it('provides isolated fictional mock sequences including correction and late history', async () => {
        const mock = createLiveTranscriptMock();
        const r = LIVE_TRANSCRIPT_MOCK_REFERENCES.finals;
        const options = { token: 'test' };
        const waiting = await mock(r, 0, options);
        expect(waiting.state).toBe('waiting');
        const finals = await mock(r, waiting.cursor, options);
        expect(finals.messages).toHaveLength(3);
        const correction = await mock(r, finals.cursor, options);
        expect(correction.messages[0]).toMatchObject({ id: 2, rev: 2, corrected: true });
        expect((await mock(r, correction.cursor, options)).history_record_id).toBeTruthy();
        expect((await createLiveTranscriptMock()(r, 0, options)).state).toBe('waiting');
        expect((await mock(LIVE_TRANSCRIPT_MOCK_REFERENCES.lagged, 0, options)).capability).toBe(
            'finals_lagged'
        );
        expect((await mock(LIVE_TRANSCRIPT_MOCK_REFERENCES.none, 0, options)).capability).toBe(
            'none'
        );
        await expect(
            mock(LIVE_TRANSCRIPT_MOCK_REFERENCES.expired, 0, options)
        ).rejects.toMatchObject({ status: 404 });
        await expect(
            mock(LIVE_TRANSCRIPT_MOCK_REFERENCES.unavailable, 0, options)
        ).rejects.toMatchObject({ status: 503 });
    });
});

describe('parseLiveTranscript revision numbering', () => {
    it('accepts the engine\'s first revision 0 and rejects negative revisions', () => {
        const base = {
            reference: '0123456789abcdef', state: 'live', agent_slug: 'front_desk',
            effective_route: { kind: 'provider', mode: 'full_agent', provider_instance: 'p', provider_kind: 'p', pipeline_name: null, components: {} },
            started_at: '2026-11-29T06:50:07.311604+00:00', observed_at: '2026-11-29T06:52:18.407428+00:00',
            capability: 'finals', history_stored: true, history_record_id: null, cursor: 1, reset: false, truncated: false,
        };
        const message = { id: 1, seq: 1, rev: 0, role: 'ava', text: 'Hello', at: '2026-11-29T06:50:08+00:00', final: true, corrected: false, interrupted: false };
        expect(parseLiveTranscript({ ...base, messages: [message] }, base.reference).messages[0].rev).toBe(0);
        expect(() => parseLiveTranscript({ ...base, messages: [{ ...message, rev: -1 }] }, base.reference)).toThrow();
    });
});
