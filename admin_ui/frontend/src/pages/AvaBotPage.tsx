import FrogmanConnection from '../components/avabot/FrogmanConnection';
import RemoveBot from '../components/avabot/RemoveBot';
import FrogmanGroups from '../components/avabot/FrogmanGroups';
import FrogmanMembers from '../components/avabot/FrogmanMembers';
import PhoneLines from '../components/avabot/PhoneLines';
import AlertSettings from '../components/avabot/AlertSettings';
import ChatOperations, { type ActionTarget, type ChatAction } from '../components/avabot/ChatOperations';
import ChatEngineBackups from '../components/avabot/ChatEngineBackups';
import CallCardsRow from '../components/avabot/CallCardsRow';
import CuratedReads from '../components/pbx/CuratedReads';
import CallingControls from '../components/avabot/CallingControls';
import BusinessProfile from '../components/avabot/BusinessProfile';
import ChatApprovalSettings from '../components/avabot/ChatApprovalSettings';
import ExternalSetupGuide from '../components/avabot/ExternalSetupGuide';
import HelpTooltip from '../components/ui/HelpTooltip';
import axios from 'axios';
import { useLocation } from 'react-router-dom';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { hasActiveSave, hasPendingSettings } from '../hooks/settingsNavigation';
import AssistantActivity from '../components/chat/AssistantActivity';
import ReportsPanel from '../components/avabot/ReportsPanel';
import NativeChannelSettings from '../components/avabot/NativeChannelSettings';
import TelegramGroups from '../components/avabot/TelegramGroups';
import BotPeople from '../components/avabot/BotPeople';
import MakeItYours from '../components/avabot/MakeItYours';
import WhatsAppServiceState from '../components/avabot/WhatsAppServiceState';
import OnboardingStepper from '../components/avabot/onboarding/OnboardingStepper';
import { STORAGE_KEY as ONBOARDING_KEY } from '../components/avabot/onboarding/useOnboardingState';
import { TelegramSettings, TestChat, useBotStatus, type BotStatus } from '../components/avabot/BotSetup';
import HostNetworkCause from '../components/avabot/HostNetworkCause';
import AgentInstallState, { agentNeedsRetry } from '../components/avabot/AgentInstallState';
import AgentSwitch from '../components/avabot/AgentSwitch';
import { detail, httpStatus, type AgentSummary } from '../api/avaBotOnboarding';
import { Button, ChipGroup, PageHeader, StatusBadge, Tabs, type BadgeTone } from '../components/ui';
import { Figure, SummaryCard } from '../components/ui/SummaryCard';
import { SecretInput } from '../components/ui/SecretInput';
import { formatAgo, formatDateHuman } from '../utils/formatDate';

const channelLabel = (channel:string|null) => channel === null ? 'No channel configured' : (({telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'} as Record<string,string>)[channel] || channel);
const licenseExtension = (status:BotStatus) => 'mailto:support@jugaar.llc?subject='+encodeURIComponent('AVA Bot license extension')+'&body='+encodeURIComponent('Installation ID: '+status.install_id+'\nCore version: '+status.core_version);

type BotSummary = {
    connection:{channel:string|null;status:string;last_report_at:string|null;data_kept?:boolean;
        /** Optional-service install outcome; absent on older Admin builds. */
        clock?:{reason:'clock_moved_back';resume_at:string};
        signing?:{reason:'health_time_missing'|'health_time_corrupt';repair:'validated_marker'|'private_backup'};
        install_error?:'disabled'|'failed'|null;install_error_detail?:string|null};
    /** The optional agent beside the bot; absent on older Admin builds. */
    agent?:AgentSummary;
    today:{requests:number|null;replies_delivered:number|null};
    /** Replies delivered since midnight UTC (B9); absent on older Admin builds. */
    replies_delivered_today?:number|null;
    lifetime:{requests:number|null;replies_delivered:number|null};
    approvals:{enabled:boolean|null;used_today:number|null;limit:number;undo_available:boolean|null;undo_expires_at:string|null};
    /** Guided setup progress; absent on older Admin builds. */
    onboarding?:{last_step:number|null;completed_at:string|null};
    license:{state:string|null;expires_at:string|null};
};

const sentence = (text:string) => text.charAt(0).toUpperCase()+text.slice(1);
const clock = (iso:string) => { const at=new Date(iso); return Number.isFinite(at.getTime()) ? at.toLocaleTimeString([], {hour:'numeric',minute:'2-digit'}) : ''; };
const human = (iso:string) => formatDateHuman(iso) || iso;

type Tool = 'Actions'|'Alerts';
type Place = {tab:string; tool?:Tool; drawer?:string|null};
type Channel = 'telegram'|'slack'|'whatsapp';
/** Old section links land on the tab, chip and drawer that now hold them. */
const linkedPlace = (search:string,hash:string):Place|undefined => {
    const link=hash.toLowerCase();
    if (new URLSearchParams(search).has('draft') || link==='#calling') return {tab:'Tools',tool:'Actions',drawer:'calls'};
    if (link==='#channels') return {tab:'Channels'};
    if (link==='#profile') return {tab:'Profile'};
    if (link==='#operations') return {tab:'Tools',tool:'Actions',drawer:null};
    if (link==='#frogman') return {tab:'Tools',tool:'Actions',drawer:'freepbx'};
    if (link==='#alerts' || link==='#phone-lines') return {tab:'Tools',tool:'Alerts',drawer:null};
    return undefined;
};

/** Never connected: the status reports no installation on any channel (absent fields mean an older build, so not "never"). */
const neverConnected = (status:BotStatus|null) => status?.installation_epoch === null
    && (['slack','whatsapp'] as const).every(channel=>status.channels?.[channel]?.installation_epoch == null);

const tabs = ['Overview','Channels','Tools','Profile','People','Activity','Reports'].map(label=>({id:label,label}));
const toolChips = [{value:'Actions',label:'Actions'},{value:'Alerts',label:'Alerts'}] as const;
const dot = (tone:string) => <i aria-hidden="true" className={'h-2 w-2 flex-none rounded-full '+tone}/>;
const channelTone = (state?:string, enabled?:boolean) => state==='ready' ? 'bg-success' : enabled ? 'bg-warning' : 'bg-muted-foreground/40';
const frogmanBadge = (settings:{enabled:boolean;token_set:boolean}|null):[string,BadgeTone] => !settings ? ['Not read','neutral']
    : settings.enabled && settings.token_set ? ['Checks on','completed'] : settings.token_set ? ['Checks off','abandoned'] : ['Not connected','neutral'];

function NameSync({status}:{status:BotStatus}) {
    if (status.telegram_name_sync === undefined) return null;
    const line = status.telegram_name_sync==='ok' ? 'Bot name and description match Profile.'
        : status.telegram_name_sync==='failed' ? 'Last sync failed'+(status.telegram_name_sync_error ? ' · '+status.telegram_name_sync_error : '')
        : 'Not synced yet.';
    return <section aria-label="Telegram name sync" className="rounded-lg border bg-card p-4">
        <div className="flex items-center gap-1 text-sm font-medium">Name sync<HelpTooltip ariaLabel="About name sync" content="AVA sets the bot’s Telegram name and description from Profile after you connect and whenever you save Profile."/></div>
        <p className={'text-sm '+(status.telegram_name_sync==='failed' ? 'text-danger' : 'text-muted-foreground')}>{line}</p>
    </section>;
}

function License({status,saved,state,expiresAt}: {status:BotStatus; saved:(v:BotStatus)=>void; state?:string|null; expiresAt?:string|null}) {
    const [key,setKey]=useState('');
    const [error,setError]=useState('');
    const [busy,setBusy]=useState(false);
    const current=state ?? status.license_state;
    // One status line, for example "Trial · 30 days left · ends 29 Dec 2026".
    const line=[...(current ? [sentence(current)] : []),
        ...(status.days_remaining!=null && current!=='licensed' && current!=='idle' ? [status.days_remaining+' days left'] : []),
        ...(expiresAt ? ['ends '+human(expiresAt)] : [])];
    async function save() {
        setBusy(true);setError('');
        try {
            const {data}=await axios.put<BotStatus>('/api/chat/bot',{expected:status.generation,license_key:key});
            setKey('');saved(data);
        } catch {setError('AVA could not confirm the license change. Refresh bot status and check the saved key status before re-entering the key for this installation.');}
        finally {setBusy(false);}
    }
    return <section id="ava-license" aria-labelledby="ava-license-form-title" className="space-y-3 rounded-lg border bg-card p-4">
        <h2 id="ava-license-form-title" className="font-semibold">Trial and license</h2>
        {line.length > 0 && <p className="text-sm text-muted-foreground">{line.join(' · ')}</p>}
        {status.warn && <p role="status" className="text-sm">Request an extension to keep chat available.</p>}
        <div className="flex flex-wrap items-end gap-2">
            <div className="min-w-[16rem] flex-1"><SecretInput name="ava_bot_license_key" label="License key" tooltip="The bot verifies the key for this installation."
                value={key || (status.license_key_set ? {set:true} : '')} onChange={setKey}/></div>
            <Button variant="secondary" disabled={!key || busy} onClick={()=>void save()}>Save license key</Button>
            <a className="inline-flex items-center rounded-lg border border-border px-3 py-2 text-sm font-medium hover:bg-surface-2" href={licenseExtension(status)}>Request extension</a>
        </div>
        {error && <p role="alert">{error}</p>}
        <ExternalSetupGuide title="Enter an AVA Bot license" summary="How to get a key"/>
    </section>;
}

export default function AvaBotPage({named,capabilities=[]}: {named:boolean;capabilities?:readonly string[]}) {
    const [frogmanConnection,setFrogmanConnection]=useState<{version?:number;blocked:boolean}>({blocked:true});
    const [frogmanGroup,setFrogmanGroup]=useState<{version:number;connection:number;enabled:boolean}|null>(null);
    const connectionChanged=useCallback((version:number|null)=>setFrogmanConnection(old=>version===null
        ? old.blocked?old:{...old,blocked:true}
        : old.version===version&&!old.blocked?old:{version,blocked:false}),[]);
    const groupChanged=useCallback((version:number,connection:number,enabled:boolean)=>setFrogmanGroup(old=>old?.version===version&&old.connection===connection&&old.enabled===enabled?old:{version,connection,enabled}),[]);
    const membersVersion = !frogmanConnection.blocked && frogmanGroup?.enabled && frogmanGroup.connection === frogmanConnection.version ? frogmanGroup.version : undefined;
    const location=useLocation();
    const initial=linkedPlace(location.search,location.hash);
    const [tab,setTab]=useState(initial?.tab || 'Overview');
    const [tool,setTool]=useState<Tool>(initial?.tool || 'Actions');
    const [drawer,setDrawer]=useState<string|null>(initial?.drawer ?? null);
    const [channelChip,setChannelChip]=useState<Channel>('telegram');
    const processedLocation=useRef(location.key+'|'+location.search+'|'+location.hash);
    const {confirm}=useConfirmDialog();
    /** Unsaved settings stay unless the operator discards them; an active save always stays. */
    const leaveOk=useCallback(async()=>{
        if (!hasPendingSettings()) return true;
        if (hasActiveSave()) return false;
        const discard=await confirm({title:'Discard unsaved changes?',description:tab==='Profile'?'Your business profile has unsaved edits.':
            drawer==='calls'?'Your calling controls have unsaved edits.':tool==='Alerts'?'Your alert rules have unsaved edits.':'Your chat action settings have unsaved edits.',
            confirmText:'Discard changes',cancelText:'Keep editing',variant:'destructive'});
        return discard && !hasActiveSave();
    },[confirm,tab,tool,drawer]);
    const go=useCallback(async(next:Place) => {
        const nextTool=next.tool ?? tool;
        const nextDrawer=next.drawer === undefined ? (next.tab==='Tools' && nextTool===tool ? drawer : null) : next.drawer;
        const leaving=(next.tab!==tab && (tab==='Profile'||tab==='Tools')) || (tab==='Tools' && (nextTool!==tool || (drawer!==null && nextDrawer!==drawer)));
        if (next.tab===tab && nextTool===tool && nextDrawer===drawer) return;
        if (leaving && !(await leaveOk())) return;
        setTab(next.tab);setTool(nextTool);setDrawer(nextDrawer);
    },[tab,tool,drawer,leaveOk]);
    const selectTab=useCallback((next:string)=>go(next==='Alerts' ? {tab:'Tools',tool:'Alerts'} : {tab:next}),[go]);
    useEffect(()=>{
        const request=location.key+'|'+location.search+'|'+location.hash;
        if(processedLocation.current===request)return;
        processedLocation.current=request;
        const next=linkedPlace(location.search,location.hash);
        if(next)void go(next);
    },[location.key,location.search,location.hash,go]);
    useEffect(()=>{
        if(tab==='Tools' && tool==='Alerts' && location.hash.toLowerCase()==='#phone-lines')document.getElementById('phone-lines-title')?.focus();
    },[tab,tool,location.hash,location.key]);
    const canReadConfig=capabilities.includes('config.read');
    const [frogmanSettings,setFrogmanSettings]=useState<{enabled:boolean;token_set:boolean}|null>(null);
    useEffect(()=>{
        if(tab!=='Tools' || !canReadConfig)return;
        const control=new AbortController();
        axios.get('/api/frogman/settings',{signal:control.signal}).then(({data})=>{
            if(!control.signal.aborted)setFrogmanSettings(typeof data?.enabled==='boolean' && typeof data?.token_set==='boolean' ? {enabled:data.enabled,token_set:data.token_set} : null);
        }).catch(()=>{if(!control.signal.aborted)setFrogmanSettings(null);});
        return ()=>control.abort();
    },[tab,canReadConfig,drawer]);
    const [summary,setSummary]=useState<BotSummary|null>(null);
    const summarySequence=useRef(0);
    const refreshSummary=useCallback(async()=>{
        const sequence=++summarySequence.current;
        try {
            const {data}=await axios.get<BotSummary>('/api/ava-bot/summary');
            if(sequence !== summarySequence.current)return;
            setSummary(data?.connection && data?.today && data?.lifetime && data?.approvals && data?.license ? data : null);
        } catch {if(sequence === summarySequence.current)setSummary(null);}
    },[]);
    useEffect(()=>{const sequence=summarySequence;void refreshSummary();return()=>{sequence.current++;};},[refreshSummary]);
    const [approvalEnabled,setApprovalEnabled]=useState<boolean|null>(null);
    const [retrying,setRetrying]=useState(false);
    const [installResult,setInstallResult]=useState('');
    const {status,error,saved,refresh}=useBotStatus();
    async function retryPackage(enableHarness = false) {
        setRetrying(true); setInstallResult('');
        try {
            const {data}=await axios.post('/api/chat/bot/retry',enableHarness ? {enable_harness:true} : {});
            setInstallResult(enableHarness ? (data.status === 'running' ? 'The agent lane is already running.' : 'Agent lane activation requested. Waiting for its status report.') : data.status === 'disabled' ? 'The optional service is disabled on this installation.' :
                data.agent?.status === 'installing' ? 'Installation retry started. The assistant upgrade installs in the background; its state shows here.' :
                'Installation retry completed. Waiting for the bot to report its status.');
            await Promise.allSettled([refresh(),refreshSummary()]);
        } catch (failure) {
            setInstallResult(([409,503].includes(httpStatus(failure) ?? 0) && detail(failure)) || 'AVA could not confirm the optional service started. Select Refresh bot status. If it stays offline, ask the host operator to check the ava_bot service before retrying.');
            await Promise.allSettled([refresh(),refreshSummary()]);
        }
        finally {setRetrying(false);}
    }
    const approvalState=approvalEnabled ?? summary?.approvals.enabled;
    const licenseState=summary?.license.state || status?.license_state;
    const licenseDeadline=summary?.license.expires_at;
    const channel=channelLabel(summary ? summary.connection.channel : 'telegram');
    const connectionState=summary?.connection.data_kept ? 'Not installed, data kept' : licenseState==='expired' || licenseState==='lapsed' ? 'Licence expired, data kept' : summary?.connection.status.replace(/_/g,' ') || status?.channel_state.replace(/_/g,' ') || 'Awaiting bot status';
    const online=summary ? summary.connection.status==='online' : status?.channel_state==='ready';
    const offline=summary ? summary.connection.status==='offline' : status?.channel_state==='offline';
    const lastReport=summary?.connection.last_report_at || (status?.last_seen_at != null ? new Date(status.last_seen_at*1000).toISOString() : null);
    const lifetimeReplies=summary?.lifetime.replies_delivered ?? status?.exchange_count;
    // Retry repairs the one package while preserving captured lane intent.
    const canRetry=summary?.agent?.lane !== 'off' && !summary?.connection.data_kept && (summary?.connection.install_error === 'failed' || status?.channel_state === 'offline' || (online && agentNeedsRetry(summary?.agent)));
    const [setupStep,setSetupStep]=useState<1|2|null>(null);
    // A started flow stays on screen until Done or Close, even after the bot comes online mid-flow.
    const [flowStarted,setFlowStarted]=useState(()=>{try{return sessionStorage.getItem(ONBOARDING_KEY)!==null;}catch{return false;}});
    const firstSetup=!!summary && !summary.connection.data_kept && summary.connection.status!=='removing' && summary.connection.status!=='online' && neverConnected(status);
    useEffect(()=>{if(firstSetup)setFlowStarted(true);},[firstSetup]);
    // Close setup hides the flow for this page visit, also before any channel is connected.
    const [dismissed,setDismissed]=useState(false);
    const showSetup=!summary?.connection.data_kept && summary?.connection.status!=='removing' && (setupStep!==null || (!dismissed && (flowStarted || firstSetup)));
    const endSetup=()=>{try{sessionStorage.removeItem(ONBOARDING_KEY);}catch{/* storage unavailable */}setFlowStarted(false);setSetupStep(null);};
    const closeSetup=()=>{endSetup();setDismissed(true);};
    const allTime=[...(summary?.lifetime.requests != null ? [`${summary.lifetime.requests} requests`] : []), ...(lifetimeReplies != null ? [`${lifetimeReplies} replies delivered`] : [])];
    const [actionsRevision,setActionsRevision]=useState(0);
    const policyChanged=useCallback((enabled:boolean|null)=>{
        if(enabled===null)return;
        setApprovalEnabled(enabled);setActionsRevision(value=>value+1);
    },[]);
    const actionsChanged=useCallback((data:{actions:ChatAction[]})=>{
        const apply=data.actions.find(action=>action.name==='proposal.apply');
        if(apply)setApprovalEnabled(apply.enabled);
        void refreshSummary();
    },[refreshSummary]);
    const undo=summary?.approvals.undo_available==null ? undefined : summary.approvals.undo_available
        ? `undo open${summary.approvals.undo_expires_at ? ' until '+clock(summary.approvals.undo_expires_at) : ''}` : 'no undo open';
    const canManagePbx=named && capabilities.includes('config.approve');
    const [frogmanLabel,frogmanTone]=frogmanBadge(frogmanSettings);
    const targets:ActionTarget[]=[
        {id:'approval',anchor:action=>action.name==='proposal.apply',title:'Apply proposed changes',
            line:'Linked admins can approve a reviewed change from a direct chat.',
            tip:'Limited to 5 approvals per installation per UTC day. Each change is recorded on Home. The approver can undo from the result card within 10 minutes.',
            status:undo,render:()=><div className="space-y-2 rounded-md border border-border p-3">
                <ChatApprovalSettings onPolicyChange={policyChanged}/>
                {undo && <StatusBadge>{sentence(undo)}</StatusBadge>}
            </div>},
        {id:'engines',anchor:action=>action.name==='engine.switch',title:'Switch engines',
            line:'Move an agent to its backup engine after a confirmation card.',
            tip:'AVA checks each configured backup before showing the review. A key or account check does not prove a call will work.',
            render:()=><ChatEngineBackups/>},
        {id:'calls',anchor:action=>action.name==='call.place',title:'Make calls',drawer:true,
            line:'Place an outbound call or call someone back from chat.',
            tip:'Only accounts allowed under Who may ask can request calls. Numbers on the do-not-call list are refused.',
            render:()=><CallingControls/>},
        {id:'pbx',anchor:()=>false,requiresData:true,title:'Check trunks and the PBX',
            line:'Choose which Asterisk measurements people can request in chat.',
            tip:'Read-only checks against the local Asterisk. Alerts for trunks use the same registration checks.',
            render:()=><CuratedReads canManage/>},
        ...(canReadConfig ? [{id:'freepbx',anchor:()=>false,title:'Full FreePBX control',drawer:true,
            line:'Read ring groups and change members through FreePBX, after a confirmation card.',
            tip:'Optional. Needs the Frogman module on FreePBX and a dedicated read-level token. Choose the information AVA may read; changes always go through a review card.',
            badge:<StatusBadge tone={frogmanTone}>{frogmanLabel}</StatusBadge>,
            render:()=><div className="space-y-6">
                <section aria-labelledby="freepbx-connect" className="space-y-2"><h3 id="freepbx-connect" className="text-sm font-semibold">1 · Connect</h3>
                    <FrogmanConnection canManage={canManagePbx} onConnectionChange={connectionChanged}/></section>
                <section aria-labelledby="freepbx-read" className="space-y-2"><h3 id="freepbx-read" className="text-sm font-semibold">2 · What AVA may read</h3>
                    <FrogmanGroups canManage={canManagePbx} connectionVersion={frogmanConnection.version} blocked={frogmanConnection.blocked} onRevision={groupChanged}/></section>
                {named && capabilities.includes('calls.content') && <section aria-labelledby="freepbx-propose" className="space-y-2">
                    <h3 id="freepbx-propose" className="text-sm font-semibold">3 · Changes AVA may propose</h3>
                    <FrogmanMembers key={`${frogmanConnection.version}/${membersVersion}`}
                        connectionVersion={frogmanConnection.version} groupVersion={membersVersion}/></section>}
            </div>} satisfies ActionTarget] : []),
    ];
    const channelPanel=(channel:Channel):ReactNode=>{
        if(!status)return null;
        if(channel==='telegram')return <><TelegramSettings key={'telegram-settings-'+status.generation} status={status} saved={saved}/><NameSync status={status}/>
            {status.installation_epoch != null ? <TelegramGroups key={'telegram-groups-'+status.installation_epoch} epoch={status.installation_epoch} username={status.telegram_username}/> : <p className="text-sm text-muted-foreground">Connect Telegram to approve groups for this bot.</p>}</>;
        const native=status.channels?.[channel];
        if(!native)return <p className="text-sm text-muted-foreground">Update AVA to connect {channel==='slack'?'Slack':'WhatsApp'}.</p>;
        return <>
            {channel==='whatsapp' && <WhatsAppServiceState/>}
            <NativeChannelSettings key={channel+'-settings-'+native.generation} channel={channel} status={native} refresh={refresh}/>
            {native.installation_epoch!=null && <TelegramGroups key={channel+'-groups-'+native.installation_epoch} channel={channel} epoch={native.installation_epoch}/>}
        </>;
    };
    return <div className="space-y-5">
        <PageHeader title="AVA Bot" readiness={{label:`${channel} · ${connectionState}`, ready:online ? true : offline ? false : undefined,
            facts:[`Chat approval ${approvalState == null ? 'awaiting setting' : approvalState ? 'on' : 'off'}`, ...(summary?.today.requests != null ? [`${summary.today.requests} requests today (UTC)`] : [])]}} actions={<>
            <Button size="sm" variant="secondary" onClick={()=>void Promise.allSettled([refresh(),refreshSummary()])}>Refresh bot status</Button>
            <RemoveBot onRemoved={erase=>{if(erase)endSetup();void Promise.allSettled([refresh(),refreshSummary()]);}}/>
            {summary?.connection.data_kept && <Button size="sm" variant="secondary" disabled={retrying} onClick={()=>void retryPackage()}>Reinstall AVA Bot</Button>}
            {summary?.agent?.lane === 'off' && <span className="inline-flex items-center gap-1">
                <Button size="sm" variant="secondary" disabled={retrying} onClick={()=>void retryPackage(true)}>Turn on the agent lane</Button>
                <HelpTooltip ariaLabel="About turning on the agent lane" content="Explicitly enables the agent lane in AVA Bot and restarts the package. Chat channels restart too. The Tools switch keeps its saved routing policy; turning on this lane does not change it."/>
            </span>}
            {canRetry && <Button size="sm" id="retry-bot-install" disabled={retrying} variant="secondary" onClick={()=>void retryPackage()}>Retry optional installation</Button>}
        </>}/>
        <Tabs tabs={tabs} value={tab} onChange={next=>void selectTab(next)} label="AVA Bot">
            <div className="space-y-4 pt-4">
                {error && <p role="alert">{error}</p>}
                {tab === 'Overview' && <ChatApprovalSettings onPolicyChange={setApprovalEnabled} renderOverview={()=><>
                    {showSetup ? <OnboardingStepper key={setupStep ?? 'first'} named={named} initialStep={setupStep ?? undefined}
                        onOpenChannels={()=>void go({tab:'Channels'})}
                        onOpenProfile={()=>{
                            // Keep the flow: it reopens at its stored step when Overview is shown again.
                            setFlowStarted(true);setDismissed(false);setSetupStep(null);void go({tab:'Profile'});
                        }}
                        onClose={closeSetup}
                        onFinish={()=>{endSetup();setDismissed(true);void Promise.allSettled([refresh(),refreshSummary()]);}}/> : <>
                    <div aria-label="AVA Bot overview" className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
                        <SummaryCard title="Connection" meta={summary ? channelLabel(summary.connection.channel) : 'Telegram'}
                            footnote={canRetry ? <a className="text-brand-text hover:underline" href="#retry-bot-install">Retry optional installation →</a> : undefined}>
                            <Figure className="mt-3" value={<span className={offline ? 'text-danger' : online ? 'text-success' : undefined}>{sentence(connectionState)}</span>} caption="Status"/>
                            <div className="mt-3 flex flex-wrap gap-1.5">
                                {lastReport && <StatusBadge>{`Last report ${formatAgo(lastReport) || human(lastReport)}`}</StatusBadge>}
                                {status?.channel_state === 'offline' && <StatusBadge>Service has not reported recently</StatusBadge>}
                                {status?.last_error && <StatusBadge tone="failed">{sentence(status.last_error.replace(/_/g,' '))}</StatusBadge>}
                            </div>
                            {summary?.connection.clock && <p role="status" className="mt-2 text-xs text-danger">The server clock moved back; chat resumes at {human(summary.connection.clock.resume_at)}.</p>}
                            {summary?.connection.signing && <div role="status" className="mt-2 space-y-2 text-xs text-danger">
                                <p>{summary.connection.signing.reason==='health_time_missing'
                                    ? "The bot's Health signing-time file is missing."
                                    : "The bot's Health signing-time metadata is damaged."}</p>
                                {summary.connection.signing.repair==='validated_marker' ? <>
                                    <p>Restore it from the validated timestamp backup, keeping your existing Compose project and file options:</p>
                                    <code className="block break-all">docker compose --profile ava-bot exec -T ava_bot python -m ava_bot.pairing --repair-health-time</code>
                                </> : <p>Restore the original private backup. Do not delete signing-time metadata or reset it from the server clock.</p>}
                            </div>}
                            {installResult && <p role="status" className="mt-2 text-xs">{installResult}</p>}
                            {summary?.connection.install_error && <div role="alert" className="mt-2 text-xs text-danger">
                                <p>{summary.connection.install_error==='disabled' ? 'The chat service is turned off on this server.' : 'The chat service could not be installed.'}</p>
                                {summary.connection.install_error_detail && <p>{summary.connection.install_error_detail}</p>}
                            </div>}
                            {(summary?.connection.install_error === 'failed' || offline) &&
                                <HostNetworkCause profile="ava-bot" onFixed={()=>void Promise.allSettled([refresh(),refreshSummary()])}/>}
                            {status?.channel_state === 'version_mismatch' && <p className="mt-2 text-xs">Update Core and the bot to compatible versions.</p>}
                            <AgentInstallState agent={summary?.agent} onFixed={()=>void refreshSummary()}/>
                        </SummaryCard>
                        <SummaryCard title="Chat today" meta="UTC day" footnote="Each chat service stores the messages you send to it.">
                            {summary ? <div className="mt-3 flex gap-6">
                                <Figure value={summary.today.requests ?? '—'} caption="Requests"/>
                                <Figure value={summary.replies_delivered_today ?? summary.today.replies_delivered ?? '—'} caption="Replies delivered"/>
                            </div> : <p className="mt-3 text-xs text-muted-foreground">Refresh bot status to load UTC-day chat counts.</p>}
                            {summary && summary.today.requests == null && <p className="mt-2 text-xs text-muted-foreground">Requests are not separately counted.</p>}
                            {allTime.length > 0 && <p className="mt-2 text-xs text-muted-foreground tabular-nums">{`All time: ${allTime.join(' · ')}`}</p>}
                            {status && <div className="mt-2 text-sm"><TestChat status={status}/></div>}
                        </SummaryCard>
                        <SummaryCard title="Chat approval" meta="Changes proposed in chat"
                            footnote={<button type="button" className="text-brand-text hover:underline" onClick={()=>void go({tab:'Tools',tool:'Actions',drawer:null})}>Change under Tools →</button>}>
                            <div className="mt-3 flex gap-6">
                                <Figure value={approvalState == null ? '—' : approvalState ? 'On' : 'Off'} caption="Status"/>
                                {summary?.approvals.used_today != null && <Figure value={`${summary.approvals.used_today} / ${summary.approvals.limit}`} caption="Used today"/>}
                            </div>
                            {summary?.approvals.undo_available != null && <div className="mt-3 flex flex-wrap gap-1.5">
                                <StatusBadge>{summary.approvals.undo_available ? `Undo open${summary.approvals.undo_expires_at ? ` until ${clock(summary.approvals.undo_expires_at)}` : ''}` : 'No active undo window'}</StatusBadge>
                            </div>}
                        </SummaryCard>
                        <SummaryCard title="License" meta="Trial and license"
                            footnote={licenseState !== 'grace' && licenseDeadline ? `Expires about ${human(licenseDeadline)}` : undefined}>
                            <Figure className="mt-3" value={sentence(licenseState || 'Awaiting')} caption={licenseState ? 'Status' : 'Bot status'}/>
                            {licenseState==='grace' ? <div className="mt-2 space-y-1 text-xs">
                                <p>{licenseDeadline ? `Licence expired · grace until about ${human(licenseDeadline)}` : 'Licence expired · grace end unavailable'}</p>
                                <p>{online ? 'Bot remains connected during grace.' : `Bot connection: ${connectionState}`}</p>
                            </div> : !summary && status?.days_remaining != null && status.license_state !== 'idle' && <p className="mt-2 text-xs">{status.days_remaining+' days remaining'}</p>}
                            {status && <div className="mt-3 flex flex-wrap gap-1.5">
                                <a className="inline-flex items-center rounded-md border border-brand-text/25 bg-brand-muted px-2 py-0.5 text-xs font-medium text-brand-text hover:brightness-110" href="#ava-license">{licenseState==='expired' || licenseState==='lapsed' ? 'Enter a key' : 'Enter a license key'}</a>
                                <a className="inline-flex items-center rounded-md border border-border bg-surface-2 px-2 py-0.5 text-xs font-medium text-muted-foreground hover:brightness-110" href={licenseExtension(status)}>Request extension</a>
                            </div>}
                        </SummaryCard>
                    </div>
                    <MakeItYours onTab={next=>void selectTab(next)} onSetup={step=>setSetupStep(step)} groupsPaused={status?.groups_paused}/>
                    </>}
                    {status && <License key={status.generation} status={status} state={summary?.license.state} expiresAt={summary?.license.expires_at} saved={next=>{saved(next);void refreshSummary();}}/>}
                </>}/>}
                {tab === 'Channels' && <div className="space-y-4">
                    <div className="flex flex-wrap items-center gap-2">
                        <ChipGroup label="Chat app" value={channelChip} onChange={setChannelChip} options={[
                            {value:'telegram',label:'Telegram',adornment:dot(channelTone(status?.channel_state,status?.enabled))},
                            {value:'slack',label:'Slack',adornment:dot(channelTone(status?.channels?.slack.channel_state,status?.channels?.slack.enabled))},
                            {value:'whatsapp',label:'WhatsApp',adornment:dot(channelTone(status?.channels?.whatsapp.channel_state,status?.channels?.whatsapp.enabled))},
                        ]}/>
                        <Button size="sm" variant="secondary" onClick={()=>{setSetupStep(2);setDismissed(false);void go({tab:'Overview'});}}>+ Add a chat app</Button>
                    </div>
                    <p className="text-xs text-muted-foreground">{({telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'})[channelChip]} · {(channelChip==='telegram' ? status?.channel_state : status?.channels?.[channelChip]?.channel_state)?.replace(/_/g,' ') ?? 'awaiting status'}</p>
                    {channelPanel(channelChip)}
                </div>}
                {tab === 'Tools' && <div className="space-y-4">
                    {canReadConfig && summary?.agent && summary.agent.status !== 'unavailable' && <AgentSwitch/>}
                    <ChipGroup label="Tools" value={tool} options={toolChips} onChange={next=>void go({tab:'Tools',tool:next,drawer:null})}/>
                    {tool==='Actions' ? <ChatOperations targets={targets} refreshKey={actionsRevision} drawer={drawer}
                        onDrawer={next=>void go({tab:'Tools',tool:'Actions',drawer:next})} guard={leaveOk} onChanged={actionsChanged}/>
                    : <AlertSettings cards={named ? <CallCardsRow/> : undefined}
                        trunks={named && canReadConfig ? toggle=><PhoneLines canName={capabilities.includes('config.approve')} toggle={toggle}/> : undefined}/>}
                </div>}
                {tab === 'Profile' && <BusinessProfile/>}
                {tab === 'People' && <BotPeople key={[status?.installation_epoch,status?.channels?.slack.installation_epoch,status?.channels?.whatsapp.installation_epoch].join("-")} named={named}/>}
                {tab === 'Activity' && <AssistantActivity/>}
                {tab === 'Reports' && <ReportsPanel named={named} admin capabilities={capabilities}/>}
            </div>
        </Tabs>
    </div>;
}
