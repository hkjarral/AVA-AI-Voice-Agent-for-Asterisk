import { useEffect, useState } from 'react';
import axios from 'axios';
import { Button } from '../ui';
import {ControlSocketAccess, type SocketDetection} from './ControlSocketAccess';

type Check = {
    id: string;
    title: string;
    status: string;
    detail: string;
    source: string;
    fix: string;
};
type Port = { id: string; purpose: string; protocol: string; port: number; end_port?: number };
type Report = { checks: Check[]; ports: Port[] };
const labels: Record<string, string> = {
    pass: 'Passed',
    fail: 'Failed',
    warn: 'Warning',
    unknown: 'Not checked from here',
    not_applicable: 'Not applicable',
};

export function ConnectionCheckList({ refresh = 0, socket }: { refresh?: number; socket?: SocketDetection }) {
    const [attempt, setAttempt] = useState(0);
    const [report, setReport] = useState<Report | null>(null);
    const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');
    useEffect(() => {
        let active = true;
        setState('loading');
        axios
            .get<Report>('/api/system/connection-check')
            .then(({ data }) => {
                if (!Array.isArray(data?.checks) || !Array.isArray(data?.ports)) throw Error();
                if (active) {
                    setReport(data);
                    setState('ready');
                }
            })
            .catch(() => {
                if (active) {
                    setReport(null);
                    setState('error');
                }
            });
        return () => {
            active = false;
        };
    }, [refresh, attempt]);
    return (
        <section aria-label="Connection check" className="space-y-3 rounded-lg border bg-card p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-lg font-semibold">Connection check</h2>
                <Button
                    variant="secondary"
                    disabled={state === 'loading'}
                    onClick={() => setAttempt(n => n + 1)}
                >
                    Run checks again
                </Button>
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
                        {report.checks.map(check => (
                            <li key={check.id} className="space-y-1 py-2 text-sm">
                                <div className="flex flex-wrap justify-between gap-x-3">
                                    <strong>{check.title}</strong>
                                    <span>{labels[check.status] ?? labels.unknown}</span>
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
