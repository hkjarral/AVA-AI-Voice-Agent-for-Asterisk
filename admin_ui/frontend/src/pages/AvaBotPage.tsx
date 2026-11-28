import FrogmanConnection from '../components/avabot/FrogmanConnection';
import FrogmanGroups from '../components/avabot/FrogmanGroups';
import FrogmanMembers from '../components/avabot/FrogmanMembers';
import PhoneLines from '../components/avabot/PhoneLines';
import AlertSettings from '../components/avabot/AlertSettings';
import ChatOperations from '../components/avabot/ChatOperations';
import CallingControls from '../components/avabot/CallingControls';
import BusinessProfile from '../components/avabot/BusinessProfile';
import ChatApprovalSettings from '../components/avabot/ChatApprovalSettings';
import ExternalSetupGuide from '../components/avabot/ExternalSetupGuide';
import axios from 'axios';
import { useLocation } from 'react-router-dom';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { hasActiveSave, hasPendingSettings } from '../hooks/settingsNavigation';
import AssistantActivity from '../components/chat/AssistantActivity';
import ReportsPanel from '../components/avabot/ReportsPanel';
import NativeChannelSettings from '../components/avabot/NativeChannelSettings';
import TelegramGroups from '../components/avabot/TelegramGroups';
import BotPeople from '../components/avabot/BotPeople';
import { TelegramSettings, TestChat, useBotStatus, type BotStatus } from '../components/avabot/BotSetup';
import { Button, PageHeader, Tabs } from '../components/ui';
import HelpTooltip from '../components/ui/HelpTooltip';
import { SecretInput } from '../components/ui/SecretInput';

const channelLabel = (channel:string|null) => channel === null ? 'No channel configured' : (({telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'} as Record<string,string>)[channel] || channel);
const licenseExtension = (status:BotStatus) => 'mailto:support@jugaar.llc?subject='+encodeURIComponent('AVA Bot license extension')+'&body='+encodeURIComponent('Installation ID: '+status.install_id+'\nCore version: '+status.core_version);

type BotSummary = {
    connection:{channel:string|null;status:string;last_report_at:string|null};
    today:{requests:number|null;replies_delivered:number|null};
    lifetime:{requests:number|null;replies_delivered:number|null};
    approvals:{enabled:boolean|null;used_today:number|null;limit:number;undo_available:boolean|null;undo_expires_at:string|null};
    license:{state:string|null;expires_at:string|null};
};

const linkedTab = (search:string,hash:string) => new URLSearchParams(search).has('draft') || hash.toLowerCase()==='#calling'
    ? 'Calling' : ['#operations','#frogman'].includes(hash.toLowerCase()) ? 'Operations' : ['#alerts','#phone-lines'].includes(hash.toLowerCase()) ? 'Alerts' : undefined;

const tabs = ['Overview','Channels','Alerts','Operations','Profile','People','Activity','Reports','Calling'].map(label=>({id:label,label}));

function License({status,saved}: {status:BotStatus; saved:(v:BotStatus)=>void}) {
    const [key,setKey]=useState('');
    const [error,setError]=useState('');
    const [busy,setBusy]=useState(false);
    async function save() {
        setBusy(true);setError('');
        try {
            const {data}=await axios.put<BotStatus>('/api/chat/bot',{expected:status.generation,license_key:key});
            setKey('');saved(data);
        } catch {setError('AVA could not confirm the license change. Refresh bot status and check the saved key status before re-entering the key for this installation.');}
        finally {setBusy(false);}
    }
    return <section id="ava-license" className="space-y-3 border-t pt-5">
        <h2 className="text-lg font-semibold">Trial and license</h2>
        {status.warn && <p role="status">Request an extension to keep chat available.</p>}
        <ExternalSetupGuide title="Enter an AVA Bot license"/>
        <SecretInput name="ava_bot_license_key" label="License key" tooltip="The bot verifies the key for this installation."
            value={key || (status.license_key_set ? {set:true} : '')} onChange={setKey}/>
        {error && <p role="alert">{error}</p>}
        <div className="flex flex-wrap items-center gap-4"><Button disabled={!key || busy} onClick={()=>void save()}>Save license key</Button></div>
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
    const [tab,setTab]=useState(() => linkedTab(location.search,location.hash) || 'Overview');
    const processedLocation=useRef(location.key+'|'+location.search+'|'+location.hash);
    const {confirm}=useConfirmDialog();
    const selectTab=useCallback(async(next:string) => {
        if (next===tab) return;
        if ((tab==='Profile'||tab==='Calling'||tab==='Alerts'||tab==='Operations') && hasPendingSettings()) {
            if (hasActiveSave()) return;
            const discard=await confirm({title:'Discard unsaved changes?',description:tab==='Calling'?'Your calling controls have unsaved edits.':tab==='Operations'?'Your Asterisk check settings have unsaved edits.':tab==='Alerts'?'Your alert rules have unsaved edits.':'Your business profile has unsaved edits.',
                confirmText:'Discard changes',cancelText:'Keep editing',variant:'destructive'});
            if (!discard || hasActiveSave()) return;
        }
        setTab(next);
    },[tab,confirm]);
    useEffect(()=>{
        const request=location.key+'|'+location.search+'|'+location.hash;
        if(processedLocation.current===request)return;
        processedLocation.current=request;
        const next=linkedTab(location.search,location.hash);
        if(next)void selectTab(next);
    },[location.key,location.search,location.hash,selectTab]);
    useEffect(()=>{
        if(tab==='Alerts' && location.hash.toLowerCase()==='#phone-lines')document.getElementById('phone-lines-title')?.focus();
    },[tab,location.hash,location.key]);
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
    async function retryPackage() {
        setRetrying(true); setInstallResult('');
        try {
            const {data}=await axios.post('/api/chat/bot/retry',{});
            setInstallResult(data.status === 'disabled' ? 'The optional service is disabled on this installation.' :
                'Installation retry completed. Waiting for the bot to report its status.');
            await Promise.allSettled([refresh(),refreshSummary()]);
        } catch {setInstallResult('AVA could not confirm the optional service started. Select Refresh bot status. If it stays offline, ask the host operator to check the ava_bot service before retrying.');}
        finally {setRetrying(false);}
    }
    const approvalState=approvalEnabled ?? summary?.approvals.enabled;
    const licenseState=summary?.license.state || status?.license_state;
    const licenseDeadline=summary?.license.expires_at;
    const channel=channelLabel(summary ? summary.connection.channel : 'telegram');
    const connectionState=summary?.connection.status.replace(/_/g,' ') || status?.channel_state.replace(/_/g,' ') || 'Awaiting bot status';
    return <div className="space-y-5">
        <PageHeader title="AVA Bot" description={`${channel} · ${connectionState} · Chat approval ${approvalState == null ? 'awaiting setting' : approvalState ? 'on' : 'off'}${summary?.today.requests != null ? ` · ${summary.today.requests} requests today (UTC)` : ''}`} actions={<>
            <Button variant="secondary" onClick={()=>void Promise.allSettled([refresh(),refreshSummary()])}>Refresh bot status</Button>
            {status?.channel_state === 'offline' && <Button id="retry-bot-install" disabled={retrying} variant="secondary" onClick={()=>void retryPackage()}>Retry optional installation</Button>}
        </>}/>
        <Tabs tabs={tabs} value={tab} onChange={next=>void selectTab(next)} label="AVA Bot">
            <div className="space-y-4 pt-4">
                {error && <p role="alert">{error}</p>}
                {tab === 'Overview' && <ChatApprovalSettings onPolicyChange={setApprovalEnabled} renderOverview={(enabled,approvalControls,explanation)=><>
                    <div aria-label="AVA Bot overview" className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
                        <section aria-labelledby="ava-connection-title" className="space-y-3 rounded-lg border bg-card p-4 text-sm">
                            <h2 id="ava-connection-title" className="flex items-center gap-2 font-semibold">Connection<HelpTooltip content="Whether the bot service is reporting in, and on which chat channel."/></h2>
                            <p>{summary ? `${channelLabel(summary.connection.channel)} · ${summary.connection.status.replace(/_/g,' ')}` : `Telegram · ${status?.channel_state.replace(/_/g,' ') || 'Awaiting bot status'}`}</p>
                            {(summary?.connection.last_report_at || status?.last_seen_at != null) && <p>Last report: {summary?.connection.last_report_at || new Date(status!.last_seen_at!*1000).toISOString()}</p>}
                            {status?.last_error && <p>{status.last_error.replace(/_/g,' ')}</p>}
                            {status?.channel_state === 'offline' && <><p>The optional AVA Bot service has not reported recently.</p>
                                <a className="text-primary underline" href="#retry-bot-install">Retry optional installation →</a></>}
                            {installResult && <p role="status">{installResult}</p>}
                            {status?.channel_state === 'version_mismatch' && <p>Update Core and the bot to compatible versions.</p>}
                        </section>
                        <section aria-labelledby="ava-chat-title" className="space-y-3 rounded-lg border bg-card p-4 text-sm">
                            <h2 id="ava-chat-title" className="flex items-center gap-2 font-semibold">Chat today (UTC day)<HelpTooltip content="Chat requests received and replies sent since midnight UTC."/></h2>
                            {summary ? <>
                                {summary.today.requests != null ? <p>Requests: {summary.today.requests}</p> : <p>Requests are not separately counted.</p>}
                                {summary.today.replies_delivered != null && <p>Replies delivered: {summary.today.replies_delivered}</p>}
                            </> : <p>Refresh bot status to load UTC-day chat counts.</p>}
                            {(summary?.lifetime.replies_delivered ?? status?.exchange_count) != null && <p>All time delivered replies: {summary?.lifetime.replies_delivered ?? status?.exchange_count}</p>}
                            {summary?.lifetime.requests != null && <p>All time requests: {summary.lifetime.requests}</p>}
                            <p>Each chat service stores the messages you send to it.</p>
                            {status && <TestChat status={status}/>}
                        </section>
                        <section aria-label="Chat approval summary" className="space-y-3 rounded-lg border bg-card p-4 text-sm">
                            <h2 className="flex items-center gap-2 font-semibold">Chat approval<HelpTooltip content="Changes administrators approved in chat today. The limit is five per day."/></h2>
                            {enabled === null && summary?.approvals.enabled != null && <p>Chat approval is {summary.approvals.enabled ? 'on' : 'off'}.</p>}
                            {summary?.approvals.used_today != null && <p>Used today: {summary.approvals.used_today} of {summary.approvals.limit}</p>}
                            {summary?.approvals.undo_available === true && <p>Undo window open{summary.approvals.undo_expires_at ? ` until ${summary.approvals.undo_expires_at}` : ''}</p>}
                            {summary?.approvals.undo_available === false && <p>No active undo window</p>}
                            {approvalControls}
                        </section>
                        <section aria-labelledby="ava-license-title" className="space-y-3 rounded-lg border bg-card p-4 text-sm">
                            <h2 id="ava-license-title" className="flex items-center gap-2 font-semibold">License<HelpTooltip content="Trial or license state of the separately licensed bot."/></h2>
                            {licenseState==='grace' ? <>
                                <p>{licenseDeadline ? `Licence expired · grace until about ${licenseDeadline}` : 'Licence expired · grace end unavailable'}</p>
                                <p>{(summary ? summary.connection.status==='online' : status?.channel_state==='ready') ? 'Bot remains connected during grace.' : `Bot connection: ${connectionState}`}</p>
                            </> : <>
                                <p>{licenseState || 'Awaiting license status'}{!summary && status?.days_remaining != null && status.license_state !== 'idle' && ' · '+status.days_remaining+' days remaining'}</p>
                                {licenseDeadline && <p>Expires about {licenseDeadline}</p>}
                            </>}
                            {status && <><a className="block text-primary underline" href="#ava-license">Enter a license key</a>
                                <a className="block text-primary underline" href={licenseExtension(status)}>Request extension</a></>}
                        </section>
                    </div>
                    {explanation}
                    {status && <License key={status.generation} status={status} saved={next=>{saved(next);void refreshSummary();}}/>}
                </>}/>}
                {tab === 'Channels' && status && <><TelegramSettings key={status.generation} status={status} saved={saved}/>{status.installation_epoch != null ? <TelegramGroups key={status.installation_epoch} epoch={status.installation_epoch}/> : <p>Connect Telegram to approve groups for this bot.</p>}
                    {status.channels && (['slack','whatsapp'] as const).map(channel=><div key={channel} className="space-y-3">
                        <NativeChannelSettings key={status.channels![channel].generation} channel={channel} status={status.channels![channel]} refresh={refresh}/>
                        {channel==='slack' && status.channels!.slack.installation_epoch!=null &&
                            <TelegramGroups key={status.channels!.slack.installation_epoch} channel="slack" epoch={status.channels!.slack.installation_epoch}/>}
                    </div>)}</>}
                {tab === 'Operations' && <><ChatOperations/>{capabilities.includes('config.read') && <>
                    <FrogmanConnection canManage={named && capabilities.includes('config.approve')} onConnectionChange={connectionChanged}
                        groupPanel={<FrogmanGroups canManage={named && capabilities.includes('config.approve')} connectionVersion={frogmanConnection.version} blocked={frogmanConnection.blocked} onRevision={groupChanged}/>}/>
                    {named && capabilities.includes('calls.content') && <FrogmanMembers
                        key={`${frogmanConnection.version}/${membersVersion}`}
                        connectionVersion={frogmanConnection.version} groupVersion={membersVersion}/>}
                </>}</>}
                {tab === 'Alerts' && <><AlertSettings/>{named && capabilities.includes('config.read') &&
                    <PhoneLines canName={capabilities.includes('config.approve')}/>}</>}
                {tab === 'Profile' && <BusinessProfile/>}
                {tab === 'People' && <BotPeople key={[status?.installation_epoch,status?.channels?.slack.installation_epoch,status?.channels?.whatsapp.installation_epoch].join("-")} named={named}/>}
                {tab === 'Activity' && <AssistantActivity/>}
                {tab === 'Reports' && <ReportsPanel named={named} admin capabilities={capabilities}/>}
                {tab === 'Calling' && <CallingControls/>}
            </div>
        </Tabs>
    </div>;
}
