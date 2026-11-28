import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {useNavigate, useSearchParams} from 'react-router-dom';
import {RefreshCw, Wand2} from 'lucide-react';
import axios from 'axios';
import {useAuth} from '../auth/AuthContext';
import {useConfirmDialog} from '../hooks/useConfirmDialog';
import {useQueryStore} from '../lib/query';
import {Button, PageHeader} from '../components/ui';
import HelpTooltip from '../components/ui/HelpTooltip';
import {TabStrip} from '../components/shell/TabStrip';
import type {Report} from '../components/pbx/ConnectionCheckList';
import AsteriskPage from './System/AsteriskPage';
import WhatsNewCard from './home/WhatsNewCard';
import type {Checklist} from './home/types';

const tabs = [{id:'status', label:'Status'}, {id:'whats-new', label:"What's new in 8.0"}];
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
    return <div className="space-y-6">
        <PageHeader title="Setup" description={<span className="inline-flex flex-wrap items-center gap-2">
            <span>{configured === null ? 'Setup status unavailable' : configured ? 'Setup completed' : 'Setup not completed'}</span>
            <span>· {checkedAt === null ? 'Checks not verified' : `Checks last run ${Math.max(0, Math.floor((now-checkedAt)/1000))}s ago`}</span>
            <span>·</span><span>{report ? `${report.checks.filter(check => check.status === 'fail').length} need attention` : 'Attention count not verified'}</span>
            <HelpTooltip content="Checks that failed on the last run." ariaLabel="Need attention help"/>
        </span>} actions={<div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" disabled={Boolean(progress) || operationBusy} onClick={() => void checkAgain()} title="Run detection again · Run checks again"><RefreshCw size={16}/>Run checks again</Button>
            <HelpTooltip content="Detects Asterisk again, then re-runs every connection, media, dialplan and permission check. Takes about a minute." ariaLabel="Run checks again help"/>
            {isAdmin && <><Button variant="secondary" disabled={Boolean(progress) || operationBusy} onClick={() => void openWizard()}><Wand2 size={16}/>{configured === false ? 'Run setup wizard' : 'Run setup wizard again'}</Button>
                <HelpTooltip content="Opens the guided setup. Nothing on the PBX is changed until you confirm each step inside the wizard." ariaLabel="Run setup wizard help"/></>}
        </div>}/>
        {progress && <p role="status">{progress}</p>}
        <TabStrip tabs={tabs}/>
        <div hidden={whatsNew}><AsteriskPage isAdmin={isAdmin} statusControls={controls} onBusyChange={setOperationBusy}/></div>
        <div hidden={!whatsNew}>
            {checklistError && <p role="alert">{checklistError}</p>}
            {!checklist && !checklistError && <p role="status">Loading what&apos;s new…</p>}
            {checklist && checklist.whats_new?.available !== true && <p>No 8.0 checklist is available for this installation.</p>}
            <WhatsNewCard value={checklist?.whats_new} access={{isAdmin,capabilities}} named={user?.is_recovery === false} busy={hiding} dismiss={() => void hide()} acknowledgeAgents={() => {}} forceVisible readOnly/>
        </div>
    </div>;
}
