import { useEffect, useState, type ReactNode } from 'react';
import { Button } from '../ui';
import { Line } from '../avabot/onboarding/parts';
import { restartStatus, retryRestart, type Restart } from '../../api/avaBotOnboarding';

/** A queued or running engine restart: one line, Retry while it waits, status polled every 5 s until it is done. */
export default function EngineRestart({restart, action}: {restart: Restart; action?: ReactNode}) {
    const [state, setState] = useState(restart);
    const [done, setDone] = useState(false);
    const [busy, setBusy] = useState(false);
    useEffect(() => { setState(restart); setDone(false); }, [restart]);
    const pending = state.required && !done;
    useEffect(() => {
        if (!pending) return;
        const timer = window.setInterval(() => {
            restartStatus().then(status => {
                if (status?.pending === false) setDone(true);
                else if (status?.last && typeof status.last === 'object') setState(old => ({...old, ...status.last}));
            }).catch(() => undefined);
        }, 5000);
        return () => window.clearInterval(timer);
    }, [pending]);
    async function retry() {
        setBusy(true);
        try { const next = await retryRestart(); if (next && typeof next.started === 'boolean') setState(old => ({...old, ...next})); }
        catch { setState(old => ({...old, started: false, reason: 'unavailable'})); }
        finally { setBusy(false); }
    }
    if (!state.required) return null;
    if (done) return <Line tone="ok">AVA’s engine restarted.</Line>;
    if (state.started !== false) return <Line tone="wait" action={action}>AVA is restarting its engine · no calls in progress.</Line>;
    const waiting = state.waiting_for_calls ?? 0;
    const unavailable = state.reason === 'unavailable';
    return <Line tone={unavailable ? 'err' : 'wait'} action={<><Button size="sm" variant="secondary" loading={busy} onClick={() => void retry()}>Retry</Button>{action}</>}>
        {unavailable ? 'Engine status unavailable' : `Waiting for ${waiting} call${waiting === 1 ? '' : 's'} to finish`}
    </Line>;
}
