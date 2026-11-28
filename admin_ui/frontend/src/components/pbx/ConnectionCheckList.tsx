import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import HelpTooltip from '../ui/HelpTooltip';
import { Button } from '../ui';
import {ControlSocketAccess, type SocketDetection} from './ControlSocketAccess';

export type Check = {
    id: string;
    title: string;
    status: string;
    detail: string;
    source: string;
    fix: string;
};
type Port = { id: string; purpose: string; protocol: string; port: number; end_port?: number };
export type Report = { checks: Check[]; ports: Port[] };
const labels: Record<string, string> = {
    pass: 'Passed',
    fail: 'Failed',
    warn: 'Warning',
    unknown: 'Not checked from here',
    not_applicable: 'Not applicable',
};

export function ConnectionCheckList({ refresh = 0, socket, externalControls, onRegisterRun, onReport }: {
    refresh?: number; socket?: SocketDetection; externalControls?: boolean;
    onRegisterRun?: (run: () => Promise<void>) => void; onReport?: (report: Report | null) => void;
}) {
    const [attempt, setAttempt] = useState(0);
    const [report, setReport] = useState<Report | null>(null);
    const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');
    const active = useRef(true), request = useRef(0);
    useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
    const read = useCallback(async () => {
        const ticket = ++request.current;
        setState('loading');
        try {
            const {data} = await axios.get<Report>('/api/system/connection-check');
            if (!Array.isArray(data?.checks) || !Array.isArray(data?.ports)) throw Error();
            if (active.current && ticket === request.current) { setReport(data); setState('ready'); onReport?.(data); }
        } catch {
            if (active.current && ticket === request.current) { setReport(null); setState('error'); onReport?.(null); }
        }
    }, [onReport]);
    useEffect(() => { void read(); }, [refresh, attempt, read]);
    useEffect(() => { onRegisterRun?.(read); }, [onRegisterRun, read]);
    const group = (id: string) => /dialplan|test_call|setup_journal/.test(id) ? 'Dialplan'
        : /permission|group|selinux|history_store/.test(id) ? 'Permissions'
        : /rtp|audiosocket|websocket|media|bind_/.test(id) ? 'Media' : 'Connection';
    const rank = (status: string) => status === 'fail' ? 0 : status === 'unknown' || status === 'warn' ? 1 : 2;
    const checks = externalControls ? [...(report?.checks ?? [])].sort((a,b) => rank(a.status) - rank(b.status)) : report?.checks ?? [];
    return (
        <section aria-label="Connection check" className="space-y-3 rounded-lg border bg-card p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-lg font-semibold">Connection check</h2>
                {!externalControls && <Button
                    variant="secondary"
                    disabled={state === 'loading'}
                    onClick={() => setAttempt(n => n + 1)}
                >
                    Run checks again
                </Button>}
            </div>
            <ControlSocketAccess result={socket}/>
            {state === 'loading' && <p role="status">Checking the connection…</p>}
            {state === 'error' && (
                <p role="alert">
                    Connection checks are unavailable. Run the checks again to retry.
                </p>
            )}
            {report && state === 'ready' && (
                <>
                    {!report.checks.length && <p>No check results were returned.</p>}
                    <ul className="divide-y">
                        {checks.map((check, index) => (
                            <li key={check.id} className="space-y-1 py-2 text-sm">
                                {externalControls && (index === 0 || group(check.id) !== group(checks[index - 1].id)) && <h3 className="pt-2 font-semibold">{group(check.id)}</h3>}
                                <div className="flex flex-wrap justify-between gap-x-3">
                                    <strong>{check.title}</strong>
                                    {externalControls && <HelpTooltip content={check.source + ": " + check.detail} ariaLabel={check.title + " help"}/>}
                                    <span className={externalControls ? "rounded-full border px-2 py-0.5 text-xs " + (check.status === "fail" ? "text-destructive" : check.status === "pass" ? "text-success" : "text-muted-foreground") : undefined}>{labels[check.status] ?? labels.unknown}</span>
                                </div>
                                <p>{check.detail}</p>
                                <p className="text-muted-foreground">{check.source}</p>
                                {check.fix && (
                                    <p className="whitespace-pre-wrap break-words">
                                        Suggested fix: {check.fix}
                                    </p>
                                )}
                            </li>
                        ))}
                    </ul>
                    {report.ports.length > 0 && (
                        <table className="w-full text-left text-sm">
                            <caption className="text-left font-semibold">Configured ports</caption>
                            <thead>
                                <tr>
                                    <th>Purpose</th>
                                    <th>Protocol</th>
                                    <th>Port</th>
                                </tr>
                            </thead>
                            <tbody>
                                {report.ports.map(port => (
                                    <tr key={port.id}>
                                        <td>{port.purpose}</td>
                                        <td>{port.protocol}</td>
                                        <td>
                                            {port.end_port && port.end_port !== port.port
                                                ? port.port + '–' + port.end_port
                                                : port.port}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    )}
                </>
            )}
        </section>
    );
}
