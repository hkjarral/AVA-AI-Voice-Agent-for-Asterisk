import { useEffect, useState } from 'react';
import axios from 'axios';

type LogResult = {
    found: boolean;
    available?: boolean;
    events?: { ts: string; level: string; category: string; message: string }[];
};

export default function ScopedCallLogs({ callId }: { callId: string }) {
    const [open, setOpen] = useState(false);
    const [result, setResult] = useState<LogResult | null>(null);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        if (!open) return;
        const controller = new AbortController();
        setResult(null);
        setFailed(false);
        axios
            .get<LogResult>('/api/support/call-logs', {
                params: { call_id: callId, limit: 50 },
                signal: controller.signal,
            })
            .then(({ data }) => {
                if (!controller.signal.aborted) setResult(data);
            })
            .catch(() => {
                if (!controller.signal.aborted) setFailed(true);
            });
        return () => controller.abort();
    }, [callId, open]);
    return (
        <section aria-label="Call logs">
            <button
                type="button"
                aria-expanded={open}
                onClick={() => setOpen(!open)}
                className="rounded border px-3 py-2 text-sm"
            >
                {open ? 'Hide call logs' : 'View call logs'}
            </button>
            {open && (
                <div className="mt-2 rounded border p-3 text-sm">
                    {failed ? (
                        <p role="alert">Could not load call logs.</p>
                    ) : !result ? (
                        <p role="status">Loading call logs…</p>
                    ) : !result.found || !result.available ? (
                        <p>Call logs are unavailable.</p>
                    ) : !result.events?.length ? (
                        <p>No matching events.</p>
                    ) : (
                        <ul className="max-h-64 space-y-3 overflow-auto">
                            {result.events.map((event, i) => (
                                <li key={i}>
                                    <span className="text-xs text-muted-foreground">
                                        {event.ts} · {event.level} · {event.category}
                                    </span>
                                    <p className="break-words whitespace-pre-wrap">{event.message}</p>
                                </li>
                            ))}
                        </ul>
                    )}
                </div>
            )}
        </section>
    );
}
