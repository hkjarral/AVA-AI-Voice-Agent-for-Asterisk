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
import { useCallback, useState } from 'react';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { hasActiveSave, hasPendingSettings } from '../hooks/settingsNavigation';
import AssistantActivity from '../components/chat/AssistantActivity';
import ReportsPanel from '../components/avabot/ReportsPanel';
import NativeChannelSettings from '../components/avabot/NativeChannelSettings';
import TelegramGroups from '../components/avabot/TelegramGroups';
import BotPeople from '../components/avabot/BotPeople';
import { TelegramSettings, TestChat, useBotStatus, type BotStatus } from '../components/avabot/BotSetup';
import { Button, PageHeader, Tabs } from '../components/ui';
import { SecretInput } from '../components/ui/SecretInput';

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
    const subject=encodeURIComponent('AVA Bot license extension');
    const body=encodeURIComponent('Installation ID: '+status.install_id+'\nCore version: '+status.core_version);
    return <section className="space-y-3 rounded-lg border bg-card p-4">
        <h2 className="text-lg font-semibold">Trial and license</h2>
        <p>{status.license_state ?? 'Awaiting bot status'}{status.days_remaining !== null && status.license_state !== 'idle' && ' · '+status.days_remaining+' days remaining'}</p>
        {status.warn && <p role="status">Request an extension to keep chat available.</p>}
        <ExternalSetupGuide title="Enter an AVA Bot license"/>
        <SecretInput name="ava_bot_license_key" label="License key" tooltip="The bot verifies the key for this installation."
            value={key || (status.license_key_set ? {set:true} : '')} onChange={setKey}/>
        {error && <p role="alert">{error}</p>}
        <div className="flex flex-wrap items-center gap-4"><Button disabled={!key || busy} onClick={()=>void save()}>Save license key</Button>
            <a className="text-primary underline" href={'mailto:support@jugaar.llc?subject='+subject+'&body='+body}>Request extension</a></div>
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
    const [tab,setTab]=useState(() => new URLSearchParams(window.location.search).has('draft')||window.location.hash.toLowerCase()==='#calling'
        ? 'Calling' : ['#operations','#frogman'].includes(window.location.hash.toLowerCase()) ? 'Operations' : ['#alerts','#phone-lines'].includes(window.location.hash.toLowerCase()) ? 'Alerts' : 'Overview');
    const {confirm}=useConfirmDialog();
    async function selectTab(next:string) {
        if (next===tab) return;
        if ((tab==='Profile'||tab==='Calling'||tab==='Alerts'||tab==='Operations') && hasPendingSettings()) {
            if (hasActiveSave()) return;
            const discard=await confirm({title:'Discard unsaved changes?',description:tab==='Calling'?'Your calling controls have unsaved edits.':tab==='Operations'?'Your Asterisk check settings have unsaved edits.':tab==='Alerts'?'Your alert rules have unsaved edits.':'Your business profile has unsaved edits.',
                confirmText:'Discard changes',cancelText:'Keep editing',variant:'destructive'});
            if (!discard || hasActiveSave()) return;
        }
        setTab(next);
    }
    const [retrying,setRetrying]=useState(false);
    const [installResult,setInstallResult]=useState('');
    const {status,error,saved,refresh}=useBotStatus();
    async function retryPackage() {
        setRetrying(true); setInstallResult('');
        try {
            const {data}=await axios.post('/api/chat/bot/retry',{});
            setInstallResult(data.status === 'disabled' ? 'The optional service is disabled on this installation.' :
                'Installation retry completed. Waiting for the bot to report its status.');
            await refresh();
        } catch {setInstallResult('AVA could not confirm the optional service started. Select Refresh bot status. If it stays offline, ask the host operator to check the ava_bot service before retrying.');}
        finally {setRetrying(false);}
    }
    return <div className="space-y-5">
        <PageHeader title="AVA Bot" description="Chat with AVA from a linked account. The separately licensed bot runs by default on this installation. Each chat service stores the messages you send to it."/>
        <Tabs tabs={tabs} value={tab} onChange={next=>void selectTab(next)} label="AVA Bot">
            <div className="space-y-4 pt-4">
                {error && <p role="alert">{error}</p>}
                {tab === 'Overview' && <>
                    <ChatApprovalSettings/>
                    {status && <><section className="space-y-2 rounded-lg border bg-card p-4">
                        <h2 className="text-lg font-semibold">Connection</h2>
                        <p>Telegram · {status.channel_state.replace(/_/g,' ')}</p>
                        {status.last_error && <p>{status.last_error.replace(/_/g,' ')}</p>}
                        {status.channel_state === 'offline' && <><p>The optional AVA Bot service has not reported recently.</p>
                            <Button disabled={retrying} variant="secondary" onClick={()=>void retryPackage()}>Retry optional installation</Button></>}
                        {installResult && <p role="status">{installResult}</p>}
                        {status.channel_state === 'version_mismatch' && <p>Update Core and the bot to compatible versions.</p>}
                        <p>Chat requests today · {status.activity_today}</p><p>Delivered replies · {status.exchange_count}</p><TestChat status={status}/>
                    </section><License key={status.generation} status={status} saved={saved}/></>}
                    <Button variant="secondary" onClick={()=>void refresh()}>Refresh bot status</Button></>}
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
