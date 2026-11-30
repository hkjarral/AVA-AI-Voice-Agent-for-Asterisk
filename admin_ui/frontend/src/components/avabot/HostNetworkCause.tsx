import axios from 'axios';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { Modal } from '../ui/Modal';
import { checkHostNetwork, hostNetworkFixStatus, startHostNetworkFix, TERMINAL, type HostNetworkCheck, type OptionalProfile } from '../../api/hostNetwork';

/** The copyable command for when the one-click helper cannot run. */
function Fallback({command}: {command: string}) {
    const [copied, setCopied] = useState(false);
    return <div className="mt-2 flex flex-wrap items-center gap-2">
        <code className="rounded border bg-surface-2 px-2 py-1 font-mono text-xs text-foreground">{command}</code>
        <Button size="sm" variant="ghost" onClick={() => void navigator.clipboard?.writeText(command).then(() => setCopied(true), () => undefined)}>
            {copied ? 'Copied' : 'Copy command'}</Button>
    </div>;
}

/** One line naming the detected host networking cause, with the consented one-click fix. */
export default function HostNetworkCause({profile = 'ava-bot', onFixed}: {profile?: OptionalProfile; onFixed?: () => void}) {
    const [check, setCheck] = useState<HostNetworkCheck | null>(null);
    const [asking, setAsking] = useState(false);
    const [progress, setProgress] = useState<{status: string; line?: string} | null>(null);
    const [fallback, setFallback] = useState<string | null>(null);
    const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
    const load = useCallback(async (fresh = false) => {
        try { setCheck(await checkHostNetwork(profile, fresh)); } catch { setCheck(null); }
    }, [profile]);
    useEffect(() => { void load(); return () => clearTimeout(timer.current); }, [load]);

    const poll = useCallback((jobId: string) => {
        timer.current = setTimeout(async () => {
            try {
                const job = await hostNetworkFixStatus(jobId);
                if (!TERMINAL.includes(job.status)) { setProgress({status: 'running', line: job.log[job.log.length - 1]}); poll(jobId); return; }
                setProgress({status: job.status, line: job.log[job.log.length - 1]});
                if (job.status !== 'succeeded') setFallback(job.fallback_command);
                await load(true);
                if (job.status === 'succeeded') onFixed?.();
            } catch { poll(jobId); }
        }, 2000);
    }, [load, onFixed]);

    async function fix() {
        setAsking(false); setFallback(null); setProgress({status: 'running'});
        try {
            poll((await startHostNetworkFix(profile)).job_id);
        } catch (error) {
            const detail = axios.isAxiosError(error) ? error.response?.data?.detail : null;
            setProgress({status: 'failed', line: typeof detail === 'string' ? detail : detail?.message ?? 'The host network fix could not start.'});
            setFallback(detail?.fallback_command ?? check?.fallback_command ?? null);
        }
    }

    const finding = check?.findings?.[0];
    if (!finding && !progress) return null;
    const running = progress?.status === 'running';
    return <div className="mt-2 text-sm" data-host-network={profile}>
        {finding && <div className="flex flex-wrap items-center gap-2">
            <span>{finding.sentence}</span>
            <HelpTooltip ariaLabel="About the host network fix" content={<>
                AVA&apos;s optional services run in their own Docker network and must reach AVA on this server. Fix host network
                repairs what this check found, after you confirm. If the button cannot run, run this on the server: <code>{finding.command}</code>
            </>}/>
            {check?.fixable && <Button size="sm" variant="secondary" disabled={running} onClick={() => setAsking(true)}>Fix host network</Button>}
        </div>}
        {progress && <p role="status" className="mt-1 text-xs">
            {running ? 'Fixing the host network…' : progress.status === 'succeeded' ? 'Host network fixed.' : 'The host network fix did not finish.'}
            {progress.line && <span className="block text-muted-foreground">{progress.line.replace(/^\[host-network\]\s*/, '')}</span>}
        </p>}
        {fallback && <Fallback command={fallback}/>}
        <Modal isOpen={asking} onClose={() => setAsking(false)} title="Fix host network" size="sm" footer={<>
            <Button variant="secondary" onClick={() => setAsking(false)}>Cancel</Button>
            <Button onClick={() => void fix()}>Fix host network</Button>
        </>}>
            <p className="text-sm">AVA will run its update helper with full access to this server. It will:</p>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">{(check?.fix_plan ?? []).map(line => <li key={line}>{line}</li>)}</ul>
            <p className="mt-2 text-sm text-muted-foreground">Nothing else on the server changes. Each step is skipped when it is already in place.</p>
        </Modal>
    </div>;
}
