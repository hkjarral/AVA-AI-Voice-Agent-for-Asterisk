import HelpTooltip from '../ui/HelpTooltip';
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Button, Toggle } from '../ui';

type Run = { passed: number; total: number; per_fixture: {fixture: string; ok: boolean}[] };
type Gate = {open: boolean; provider: string | null; model: string | null; qualification?: string; instructions?: string; last_run: Run | null};

export function ModelCheck({provider}: {provider: string}) {
    const [gate, setGate] = useState<Gate | null>(null);
    const [error, setError] = useState('');
    const [runAll, setRunAll] = useState(false);
    const [working, setWorking] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const active = useRef<AbortController | null>(null);
    useEffect(() => {
        const controller = new AbortController();
        setGate(null);
        setError('');
        setRunAll(false);
        setWorking(false);
        axios.get<Gate>('/api/assistant/gate', {signal:controller.signal}).then(({data}) => {
            if (!controller.signal.aborted) setGate(data);
        }).catch(() => {
            if (!controller.signal.aborted) setError('The model check status is unavailable.');
        });
        return () => { controller.abort(); active.current?.abort(); active.current = null; };
    }, [provider, attempt]);

    async function check() {
        if (!gate?.model || !gate.qualification || gate.provider !== provider || active.current) return;
        const controller = new AbortController();
        active.current = controller;
        setWorking(true);
        setError('');
        try {
            const {data} = await axios.post<Gate>('/api/assistant/gate/check',
                {provider, model:gate.model, qualification:gate.qualification, run_all:runAll}, {signal:controller.signal, timeout:0});
            if (!controller.signal.aborted) setGate(data);
        } catch (err) {
            if (!controller.signal.aborted) {
                const status = axios.isAxiosError(err) ? err.response?.status : null;
                const detail = axios.isAxiosError(err) ? err.response?.data?.detail : null;
                setError(status === 409 && detail?.code === 'operator_profile_mismatch' && typeof detail.message === 'string' ? detail.message
                    : status === 429 ? 'A check or request limit is active. Try again later.'
                    : status === 409 ? 'The saved model selection changed. Refresh its status.'
                    : 'The model check could not be completed.');
            }
        } finally {
            if (!controller.signal.aborted) { setWorking(false); active.current = null; }
        }
    }
    const failures = gate?.last_run?.per_fixture.filter(row => !row.ok) ?? [];
    return <section aria-label="Model check" className="space-y-2 text-sm">
        {error && <p role="alert">{error} <Button variant="secondary" onClick={()=>setAttempt(n=>n+1)}>Refresh status</Button></p>}
        {gate?.provider === provider && gate.model && gate.qualification ? <>
            <p role="status">{gate.open ? 'AVA can propose changes with this model.'
                : 'AVA can explain calls. Proposing changes is off until this model passes the check.'}</p>
            {gate.instructions && <p>{gate.instructions}</p>}
            <p>The check sends stage evidence from 36 synthetic calls and uses up to 72 model requests to {provider} ({gate.model}). Provider charges may apply.</p>
            <div  className="flex items-center gap-1"><label className="flex items-center gap-2">
                <Toggle role="checkbox" checked={runAll} disabled={working}
                    onChange={event=>setRunAll(event.target.checked)}/>
                Run all cases even if one fails
            </label><HelpTooltip ariaLabel="Help for this setting" content="Continue through every test case even if an earlier case fails."/></div>
            <Button variant="secondary" disabled={working} onClick={()=>void check()}>
                {working ? 'Checking model…' : 'Check this model'}</Button>
            {gate.last_run && <p>Last check passed {gate.last_run.passed} of {gate.last_run.total}.
                {failures.length > 0 && ' Failed cases: ' + failures.map(row=>row.fixture).join(', ')} </p>}
        </> : gate && <p>Apply the saved provider configuration to check this model.</p>}
    </section>;
}
