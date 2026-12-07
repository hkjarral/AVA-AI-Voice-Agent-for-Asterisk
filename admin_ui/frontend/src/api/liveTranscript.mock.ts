import {
    LiveTranscriptError,
    type LiveTranscriptData,
    type LiveTranscriptMessage,
    type LiveTranscriptTransport,
} from './liveTranscript';

export const LIVE_TRANSCRIPT_MOCK_REFERENCES = {
    finals: '0000000000000001',
    lagged: '0000000000000002',
    none: '0000000000000003',
    expired: '0000000000000004',
    unavailable: '0000000000000005',
} as const;
const at = '2026-01-01T00:00:00Z';
const message = (
    id: number,
    role: LiveTranscriptMessage['role'],
    text: string
): LiveTranscriptMessage => ({
    id,
    seq: id,
    rev: 1,
    role,
    text,
    at,
    final: true,
    corrected: false,
    interrupted: false,
});
const finals = [
    message(1, 'caller', 'Please explain the next step.'),
    message(2, 'ava', 'I can help with that task.'),
    message(3, 'caller', 'That sounds helpful.'),
];

/** Isolated deterministic transport for tests and explicit preview harnesses only. */
export function createLiveTranscriptMock(): LiveTranscriptTransport {
    const progress = new Map<string, number>();
    return async (reference, after, { signal }) => {
        if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
        const step = progress.get(reference) ?? 0;
        progress.set(reference, step + 1);
        if (
            reference === LIVE_TRANSCRIPT_MOCK_REFERENCES.expired ||
            !Object.values<string>(LIVE_TRANSCRIPT_MOCK_REFERENCES).includes(reference)
        )
            throw new LiveTranscriptError(404);
        if (reference === LIVE_TRANSCRIPT_MOCK_REFERENCES.unavailable && step < 2)
            throw new LiveTranscriptError(503);
        const capability =
            reference === LIVE_TRANSCRIPT_MOCK_REFERENCES.lagged
                ? 'finals_lagged'
                : reference === LIVE_TRANSCRIPT_MOCK_REFERENCES.none
                  ? 'none'
                  : 'finals';
        const entries =
            capability === 'none' || step === 0
                ? []
                : step === 1
                  ? finals
                  : [
                        finals[0],
                        {
                            ...finals[1],
                            text: 'I can explain the next step.',
                            seq: 4,
                            rev: 2,
                            corrected: true,
                        },
                        finals[2],
                    ];
        const cursor = entries.length ? (step === 1 ? 3 : 4) : 0;
        const data: LiveTranscriptData = {
            reference,
            state: step >= 3 ? 'ended' : entries.length ? 'live' : 'waiting',
            agent_slug: 'sample-agent',
            effective_route: {
                kind: 'provider',
                provider_instance: 'sample',
                provider_kind: 'sample',
                pipeline_name: null,
                components: {},
                mode: 'full_agent',
            },
            started_at: at,
            observed_at: at,
            capability,
            history_stored: true,
            history_record_id: step >= 3 ? 'sample-history' : null,
            cursor,
            reset: false,
            truncated: false,
            messages: entries.filter(entry => entry.seq > after).sort((a, b) => a.seq - b.seq),
        };
        return structuredClone(data);
    };
}
