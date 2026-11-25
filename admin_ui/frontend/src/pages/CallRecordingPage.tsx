import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import axios from 'axios';
import { useAuth } from '../auth/AuthContext';

export function CallRecordingPage() {
    const { hash } = useLocation();
    const { user, capabilities } = useAuth();
    const ticket = /^#[A-Za-z0-9_-]{43}$/.test(hash) ? hash.slice(1) : null;
    const allowed = user?.is_recovery === false && capabilities.includes('calls.content');
    const identity = allowed && ticket ? user?.username + '/' + ticket : null;
    const [result, setResult] = useState<{ identity: string; url: string | null } | null>(null);

    useEffect(() => {
        if (!ticket || !identity) return;
        const controller = new AbortController();
        let objectUrl: string | undefined;
        axios.get<Blob>('/api/call-feed/recordings/' + ticket, {
            responseType: 'blob', signal: controller.signal,
        }).then(({ data }) => {
            if (controller.signal.aborted) return;
            objectUrl = URL.createObjectURL(data);
            setResult({ identity, url: objectUrl });
        }).catch(() => {
            if (!controller.signal.aborted) setResult({ identity, url: null });
        });
        return () => {
            controller.abort();
            if (objectUrl) URL.revokeObjectURL(objectUrl);
        };
    }, [ticket, identity]);

    const current = identity && result?.identity === identity ? result : null;
    return <main className="mx-auto max-w-2xl p-6">
        <h1 className="mb-4 text-2xl font-semibold">Call recording</h1>
        {!allowed ? <p role="alert">Sign in with your named AVA account and call content access.</p>
            : !ticket || current?.url === null ? <p role="alert">This recording link is unavailable or has expired. Ask for Listen again in your linked chat.</p>
            : current?.url ? <audio className="w-full" aria-label="Call recording" controls src={current.url} />
            : <p role="status">Loading recording…</p>}
        <Link className="mt-6 inline-block underline" to="/history">Open Call History</Link>
    </main>;
}
