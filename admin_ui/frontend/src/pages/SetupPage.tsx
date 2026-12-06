import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {useNavigate, useSearchParams} from 'react-router-dom';
import {Check, RefreshCw} from 'lucide-react';
import {Link} from 'react-router-dom';
import axios from 'axios';
import {useAuth} from '../auth/AuthContext';
import {useConfirmDialog} from '../hooks/useConfirmDialog';
import {useQueryStore} from '../lib/query';
import {Button, Card, Figure, PageHeader, SummaryCard} from '../components/ui';
import {canVisitPage} from '../auth/pageAccess';
import type {NavAccess} from '../components/layout/nav';
import {TabStrip} from '../components/shell/TabStrip';
import type {Report} from '../components/pbx/ConnectionCheckList';
import AsteriskPage from './System/AsteriskPage';
import type {Checklist} from './home/types';

const tabs = [{id:'status', label:'Status'}, {id:'whats-new', label:"What's new in 8.0"}];
/** `GET /api/setup/summary`; each part is null when its check failed or timed out (that card is hidden). */
export interface SetupSummary {
    asterisk: {connected: boolean; version: string | null} | null;
    engine: {healthy: boolean; version: string | null} | null;
    providers: {configured: number; enabled: number; failing: number} | null;
    readiness: {ready: boolean; failing_checks: number} | null;
}
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
const tinted = (value: number, tone: string) => <span className={value > 0 ? tone : 'text-muted-foreground'}>{value}</span>;
export default function SetupPage() {
    const {isAdmin, capabilities, user} = useAuth();
    const {confirm} = useConfirmDialog();
    const navigate = useNavigate();
    const store = useQueryStore();
    const [params] = useSearchParams();
    const whatsNew = params.get('tab') === 'whats-new';
    const [configured, setConfigured] = useState<boolean | null>(null);
    const [checklist, setChecklist] = useState<Checklist | null>(null);
    const [checklistError, setChecklistError] = useState('');
    const [report, setReport] = useState<Report | null>(null);
    const [checkedAt, setCheckedAt] = useState<number | null>(null);
    const [now, setNow] = useState(Date.now());
    const [progress, setProgress] = useState('');
    const [operationBusy, setOperationBusy] = useState(false);
    const [hiding, setHiding] = useState(false);
    const [summary, setSummary] = useState<SetupSummary | null>(null);
    const [allChecks, setAllChecks] = useState(false);
    const run = useRef<() => Promise<void>>(async () => {});
    const running = useRef(false);
    const registerRun = useCallback((next: () => Promise<void>) => { run.current = next; }, []);
    const onReport = useCallback((next: Report | null) => {setReport(next); setCheckedAt(next ? Date.now() : null);}, []);
    const controls = useMemo(() => ({registerRun, onReport, onProgress:setProgress}), [registerRun, onReport]);
    useEffect(() => {
        let active = true;
        if (isAdmin) axios.get('/api/wizard/status').then(({data}) => {if (active) setConfigured(typeof data?.configured === 'boolean' ? data.configured : null);}).catch(() => {if (active) setConfigured(null);});
        axios.get<Checklist>('/api/home/checklist').then(({data}) => {
            if (active) {if (!Array.isArray(data?.items)) throw Error();setChecklist(data);}
        }).catch(() => {if (active) setChecklistError("What's new could not be loaded. Reload the page to retry.");});
        // Older servers have no summary endpoint: the cards stay hidden and every check remains below.
        if (isAdmin) axios.get<SetupSummary>('/api/setup/summary').then(({data}) => {if (active && data && typeof data === 'object') setSummary(data);}).catch(() => {});
        const timer = window.setInterval(() => setNow(Date.now()), 1000);
        return () => {active=false; window.clearInterval(timer);};
    }, [isAdmin]);
    async function checkAgain() {
        if (running.current || operationBusy) return;
        running.current = true;
        try { await run.current(); } finally {running.current = false;}
    }
    async function openWizard() {
        if (!isAdmin || operationBusy || running.current) return;
        if (await confirm({title:'Run setup wizard again?',description:'Nothing on the PBX is changed until you confirm each step inside the wizard.',confirmText:'Open setup wizard'})) navigate('/wizard');
    }
    async function hide() {
        if (!isAdmin || hiding) return;
        setHiding(true); setChecklistError('');
        try {
            await axios.post('/api/home/checklist/dismiss?item=whats-new-8.0');
            setChecklist(value => value ? {...value, whats_new:value.whats_new ? {...value.whats_new,dismissed:true} : undefined} : value);
            store.invalidate(['home/checklist']);
        } catch {setChecklistError('Could not hide the 8.0 card. Try again.');}
        finally {setHiding(false);}
    }
    const failed = report ? report.checks.filter(check => check.status === 'fail').length : null;
    const counts = report && {
        passed: report.checks.filter(check => check.status === 'pass').length,
        failed: failed ?? 0,
        unknown: report.checks.filter(check => check.status === 'unknown' || check.status === 'warn').length,
    };
    const showFailed = () => {setAllChecks(true); window.setTimeout(() => document.getElementById('setup-all-checks')?.scrollIntoView?.({block: 'start'}), 0);};
    const cards = [
        summary?.asterisk && <SummaryCard key="asterisk" title="Asterisk" meta={summary.asterisk.version ? `Version ${summary.asterisk.version}` : undefined}
            footnote={<button type="button" className="text-left text-brand-text hover:underline" onClick={showFailed}>{failed ? `Show the ${plural(failed, 'failed check')} →` : 'Show all checks →'}</button>}>
            <p className={`mt-3 text-sm font-medium ${summary.asterisk.connected ? 'text-success' : 'text-danger'}`}>{summary.asterisk.connected ? 'ARI connected' : 'ARI not connected'}</p>
            {counts && <div className="mt-3 grid grid-cols-3 gap-3"><Figure value={tinted(counts.passed, 'text-success')} caption="Passed"/><Figure value={tinted(counts.failed, 'text-brand-text')} caption="Failed"/><Figure value={tinted(counts.unknown, '')} caption="Not checked"/></div>}
        </SummaryCard>,
        summary?.engine && <SummaryCard key="engine" title="Engine" meta={summary.engine.version ? `Version ${summary.engine.version}` : undefined} footnote="AI Engine health check">
            <Figure className="mt-3" size="lg" value={<span className={summary.engine.healthy ? 'text-success' : 'text-danger'}>{summary.engine.healthy ? 'Healthy' : 'Unhealthy'}</span>} caption="Engine"/>
        </SummaryCard>,
        summary?.providers && <SummaryCard key="providers" title="Providers" meta={`${summary.providers.configured} configured`}
            footnote={<Link className="text-brand-text hover:underline" to="/providers">Change provider or key →</Link>}>
            <div className="mt-3 grid grid-cols-3 gap-3"><Figure value={summary.providers.configured} caption="Configured"/><Figure value={summary.providers.enabled} caption="Enabled"/><Figure value={tinted(summary.providers.failing, 'text-danger')} caption="Failing"/></div>
        </SummaryCard>,
        summary?.readiness && <SummaryCard key="readiness" title="Readiness" footnote={summary.readiness.failing_checks ? <button type="button" className="text-left text-brand-text hover:underline" onClick={showFailed}>Show the {plural(summary.readiness.failing_checks, 'failed check')} →</button> : 'Every check passed on the last run'}>
            <Figure className="mt-3" size="lg" value={<span className={summary.readiness.ready ? 'text-success' : 'text-brand-text'}>{summary.readiness.ready ? 'Ready' : 'Not ready'}</span>} caption={plural(summary.readiness.failing_checks, 'failing check')}/>
        </SummaryCard>,
    ].filter(Boolean);
    return <div className="space-y-6">
        <PageHeader title="Setup" readiness={{ready: configured === null ? undefined : configured && failed === 0,
            label: configured === null ? 'Setup status unavailable' : configured ? 'Setup completed' : 'Setup not completed',
            facts: [checkedAt === null ? 'Checks not verified' : `Checks last run ${Math.max(0, Math.floor((now-checkedAt)/1000))}s ago`, failed === null ? 'Attention count not verified' : `${plural(failed, 'check')} need attention`]}}
            actions={<>
            <Button variant="secondary" disabled={Boolean(progress) || operationBusy} onClick={() => void checkAgain()} title="Run detection again · Run checks again"><RefreshCw aria-hidden="true" size={14} className="mr-1"/>Run checks again</Button>
            {isAdmin && <Button variant="secondary" disabled={Boolean(progress) || operationBusy} onClick={() => void openWizard()}>{configured === false ? 'Run setup wizard' : 'Run setup wizard again'}</Button>}
        </>}/>
        {progress && <p role="status">{progress}</p>}
        <TabStrip tabs={tabs}/>
        <div hidden={whatsNew} className="space-y-4">
            {cards.length > 0 && <section aria-label="Setup status" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">{cards}</section>}
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-card px-4 py-3 text-sm">
                <span className="text-xs text-muted-foreground tabular-nums">{report ? `${plural(report.checks.length, 'check')} · ${counts?.passed ?? 0} passed` : 'Checks not verified'}</span>
                <Button variant="secondary" size="sm" aria-expanded={allChecks} aria-controls="setup-all-checks" onClick={() => setAllChecks(value => !value)}>{allChecks ? 'Hide all checks' : 'Show all checks'}</Button>
            </div>
            {/* Kept mounted while folded so detection, checks and unsaved drafts survive. */}
            <div id="setup-all-checks" hidden={!allChecks} className="scroll-mt-4"><AsteriskPage isAdmin={isAdmin} statusControls={controls} onBusyChange={setOperationBusy}/></div>
        </div>
        <div hidden={!whatsNew}>
            {checklistError && <p role="alert">{checklistError}</p>}
            {!checklist && !checklistError && <p role="status">Loading what&apos;s new…</p>}
            {checklist && checklist.whats_new?.available !== true && <p>No 8.0 checklist is available for this installation.</p>}
            <WhatsNewList value={checklist?.whats_new} access={{isAdmin,capabilities}} named={user?.is_recovery === false} busy={hiding} dismiss={() => void hide()}/>
        </div>
    </div>;
}

/** Setup's flat "What's new in 8.0" list (one line per item); the Dashboard keeps its own card. */
function WhatsNewList({value, access, named, busy, dismiss}: {value: Checklist['whats_new']; access: NavAccess; named: boolean; busy: boolean; dismiss: () => void}) {
    const {confirm} = useConfirmDialog();
    if (value?.available !== true) return null;
    const complete = value.pending?.agents === false && value.pending.asterisk === false && value.pending.chat === false;
    const items = [
        {key: 'agents', to: '/agents', label: 'Review your agents', text: "Open Agents and review each agent's provider, prompt, greeting, tools and the default choice before taking calls.", done: value.pending?.agents === false, show: canVisitPage('/agents', access)},
        {key: 'asterisk', to: '/asterisk', label: 'Check Asterisk readiness', text: 'Run the connection and setup checks, follow any repair steps, then complete the handset check with an administrator.', done: value.pending?.asterisk === false, show: canVisitPage('/asterisk', access)},
        {key: 'chat', to: '/my-chat', label: 'Link your own chat', text: 'Open My Chat, choose a service, follow its private linking steps and check that your account appears.', done: value.pending?.chat === false, show: named && canVisitPage('/my-chat', access)},
    ].filter(item => item.show);
    if (!items.length) return null;
    async function hide() {
        if (busy || !access.isAdmin) return;
        if (await confirm({title:'Hide for all administrators',description:"Hidden for every administrator; reachable again from Setup → What's new. Hiding this card does not confirm that these tasks are complete.",confirmText:'Hide for everyone'})) dismiss();
    }
    return <Card title={complete ? "What's new in 8.0 · all done" : "What's new in 8.0"} actions={access.isAdmin && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void hide()}>Hide for all administrators</Button>}>
        <ol aria-label="8.0 review checklist" className="min-w-0 list-decimal space-y-2 break-words pl-6 text-sm">
            {items.map(item => <li key={item.key}>
                {item.done && <Check aria-label="Complete" className="mr-1 inline h-4 w-4 text-success"/>}
                <Link className="font-medium text-brand-text underline" to={item.to}>{item.label}</Link>
                <span className="text-muted-foreground"> · {item.text}</span>
            </li>)}
        </ol>
        <p className="mt-3 text-xs text-muted-foreground">Hiding this list applies to all administrators. It does not confirm that these tasks are complete.</p>
    </Card>;
}
