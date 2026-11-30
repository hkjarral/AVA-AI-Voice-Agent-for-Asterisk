import ExternalSetupGuide from './ExternalSetupGuide';
import axios from 'axios';
import {useEffect, useState} from 'react';
import {Button, Field, Select, TextInput, Toggle} from '../ui';
import {SecretInput} from '../ui/SecretInput';

export type NativeChannel = 'slack' | 'whatsapp';
export type NativeStatus = {
    generation:number; enabled:boolean; installation_epoch:number|null; channel_state:string;
    proactive:boolean; template_verified:boolean; risk_acknowledged?:boolean;
    team_id?:string; app_id?:string; bot_user_id?:string; url?:string; instance?:string;
    template_name?:string|null; template_language?:string|null; template_layout?:string|null;
    sending_number?:string; mode?:string; app_token_set?:boolean; bot_token_set?:boolean; api_key_set?:boolean;
    /** Guided-setup fields; absent on older builds. */
    self_mode?:boolean; last_error?:string|null; derived?:{team_id?:string;app_id?:string}|null; identity?:'pending'|'derived'|'pinned'|'mismatch';
};
const fields = {
    slack:[['team_id','Workspace ID'],['app_id','App ID'],['bot_user_id','Bot user ID']],
    whatsapp:[['url','Evolution server URL'],['instance','Instance name'],['sending_number','Sending number or Meta phone number ID']],
} as const;
const secrets = {slack:[['app_token','App-level token'],['bot_token','Bot token']],whatsapp:[['api_key','Evolution API key']]} as const;
const linked = 'WHATSAPP-BAILEYS';
const cloud = 'WHATSAPP-BUSINESS';
const localOrigin = 'http://evolution-api:8080';

export function PairingImage() {
    const [visible,setVisible]=useState(false);
    const [png,setPng]=useState('');
    const [failed,setFailed]=useState(false);
    useEffect(()=>{
        if(!visible) return;
        const abort=new AbortController();
        let expiry:number|undefined;
        let poll:number|undefined;
        async function read() {
            try {
                const {data}=await axios.get<{png:string;expires_at:number}|null>('/api/chat/bot/channels/whatsapp/qr',{signal:abort.signal});
                if(abort.signal.aborted) return;
                window.clearTimeout(expiry);
                const remaining=data ? Math.min(45000,data.expires_at*1000-Date.now()) : 0;
                setPng(data && remaining>0 ? data.png : '');
                if(remaining>0) expiry=window.setTimeout(()=>setPng(''),remaining);
                setFailed(false);
            } catch {
                if(!abort.signal.aborted) {setPng('');setFailed(true);}
            } finally {
                if(!abort.signal.aborted) poll=window.setTimeout(()=>void read(),5000);
            }
        }
        void read();
        return ()=>{abort.abort();window.clearTimeout(expiry);window.clearTimeout(poll);};
    },[visible]);
    return <div className="space-y-2">
        <Button variant="secondary" onClick={()=>{setPng('');setVisible(v=>!v);}}>{visible?'Hide pairing image':'Show pairing image'}</Button>
        {visible && (png ? <img src={'data:image/png;base64,'+png} alt="WhatsApp linked-device pairing code" className="max-w-64 bg-white p-2"/> :
            <p role="status">{failed?'Pairing image unavailable. Check that the Evolution instance is running and waiting for a linked device. AVA checks again automatically.':'Waiting for the current pairing image.'}</p>)}
    </div>;
}

export default function NativeChannelSettings({channel,status,refresh}:{channel:NativeChannel;status:NativeStatus;refresh:()=>void|Promise<void>}) {
    const isSlack=channel==='slack';
    // Setup guides open only while nothing is configured for this channel yet.
    const unset=!status.enabled && status.installation_epoch==null && !status.app_token_set && !status.bot_token_set && !status.api_key_set && !status.sending_number;
    const name=isSlack?'Slack':'WhatsApp';
    const [enabled,setEnabled]=useState(status.enabled);
    const [local,setLocal]=useState(status.url===localOrigin);
    const [mode,setMode]=useState(status.mode || linked);
    const [ack,setAck]=useState(!!status.risk_acknowledged);
    const [selfMode,setSelfMode]=useState(!!status.self_mode);
    const [draft,setDraft]=useState<Record<string,string>>({});
    const [templateName,setTemplateName]=useState(status.template_name ?? '');
    const [language,setLanguage]=useState(status.template_language ?? '');
    const [fixedNotice,setFixedNotice]=useState(status.template_layout==='report_notice_no_parameters');
    const hasTemplate=Boolean(templateName.trim() || language.trim());
    const invalidTemplate=mode===cloud && hasTemplate && (!templateName.trim() || !language.trim() || !fixedNotice);
    const [busy,setBusy]=useState(false);
    const [error,setError]=useState('');
    const scopeChanged=!isSlack && (['url','instance'] as const).some(key=>
        draft[key]!==undefined && draft[key]!==status[key]);
    const update=(key:string,value:string)=>setDraft(previous=>{
        const next={...previous,[key]:value};
        if(!isSlack && (key==='url' || key==='instance')) delete next.api_key;
        return next;
    });
    const available = fields[channel].every(([key])=>(draft[key] ?? status[key] ?? '').trim())
        && secrets[channel].every(([key])=>draft[key] || (!scopeChanged && status[`${key}_set`]));
    async function save() {
        setBusy(true);setError('');
        try {
            const data:Record<string,unknown>={expected:status.generation,enabled,...draft};
            if(!isSlack) {
                data.mode=mode;data.risk_acknowledged=ack;
                if(typeof status.self_mode==='boolean' || selfMode) data.self_mode=mode===linked && selfMode;
                if(mode===cloud || status.template_name) {
                    const chosen=mode===cloud && hasTemplate;
                    data.template_name=chosen?templateName.trim():null;
                    data.template_language=chosen?language.trim():null;
                    data.template_layout=chosen?'report_notice_no_parameters':null;
                }
            }
            await axios.put('/api/chat/bot/channels/'+channel,data);
            setDraft({});await refresh();
        } catch {setError('Could not save '+name+' settings. Reload Channels, check the current installation and required fields in the setup guide, then save again.');}
        finally {setBusy(false);}
    }
    return <section aria-label={name+' connection'} className="space-y-3 rounded-lg border bg-card p-4">
        <h2 className="text-lg font-semibold">{name}</h2>
        {isSlack ? <div className="space-y-1 text-sm text-muted-foreground">
            <ExternalSetupGuide title="Connect a Slack workspace" expanded={unset}/>
            {status.installation_epoch != null && <p>{status.proactive?'Proactive Slack delivery is available.':'This token permits replies. Proactive Slack delivery is unavailable.'}</p>}
        </div> : <>
            <Field help="Choose the existing Evolution server or the managed local Compose profile." label="Evolution hosting"><Select value={local?'local':'existing'} onChange={e=>{
                const managed=e.target.value==='local';
                setLocal(managed);setAck(false);update('url',managed?localOrigin:'');
                if(managed)setMode(linked);
            }}>
                <option value="existing">Existing Evolution server</option><option value="local">Local Compose profile</option>
            </Select></Field>
            {local && <ExternalSetupGuide title="Prepare a local Evolution instance" expanded={unset}/>}
            <Field help="Choose dedicated linked-device pairing or the official Cloud API connection." label="Connection mode"><Select value={mode} onChange={e=>{setMode(e.target.value);setAck(false);}}>
                <option value={linked}>Linked device</option><option value={cloud} disabled={local}>Official Cloud API</option></Select></Field>
            <ExternalSetupGuide title={mode===linked?'Pair a dedicated WhatsApp number':'Connect WhatsApp Cloud through Evolution'} expanded={unset}/>
            {mode===linked ? <p className="text-sm">Linked-device pairing is unofficial. The number can be banned. Use a dedicated WhatsApp number.</p> :
            <div className="space-y-1 text-sm"><p>Official Cloud API mode follows Meta and Evolution documentation and has not been exercised against a live Meta account by the AVA project.</p>
                <p>Expose and secure Meta’s webhook on your Evolution server. AVA connects outbound to Evolution.</p>
                <p>{status.mode===cloud && status.installation_epoch!=null?'Verified by an inbound customer message.':status.enabled && status.mode===cloud ? 'Set up, not yet verified. Waiting for an authenticated inbound customer message.' : 'An authenticated inbound customer message verifies the configured connection.'}</p>
                <p>{status.mode===cloud && status.template_verified?'Notification template verified.':'Notification template delivery has not yet been verified.'}</p>
                <ExternalSetupGuide title="Choose a Cloud notification template"/>
                <Field help="Existing static notification template approved by Meta for this connection." label="Approved template name" hint="Choose an existing static notification approved by Meta.">
                    <TextInput value={templateName} onChange={e=>{setTemplateName(e.target.value);setFixedNotice(false);}}/></Field>
                <Field help="Language code of the approved notification template." label="Template language"><TextInput value={language} onChange={e=>{setLanguage(e.target.value);setFixedNotice(false);}}/></Field>
                <Field help="Confirm that this approved notification is fixed text and does not need substituted values." label="I confirm this notification has no variables" hint="Use a fixed notice such as “Your report is ready, reply to view.”">
                    <Toggle role="checkbox" aria-label="I confirm this notification has no variables" checked={fixedNotice} onChange={e=>setFixedNotice(e.target.checked)}/></Field>
                </div>}
        </>}
        <p className="text-sm">Connection status · {status.channel_state.replace(/_/g,' ')}</p>
        {fields[channel].filter(([key])=>!(local && key==='url')).map(([key,label])=><Field key={key} label={label} help={key==='url'?'HTTPS address of your Evolution server.':key==='instance'?'Evolution instance assigned to this WhatsApp connection.':key==='sending_number'?'Dedicated sending number or Meta phone number ID for this connection.':`Identifier from the ${name} application settings for this connection.`}><TextInput value={draft[key] ?? status[key] ?? ''}
            onChange={e=>{update(key,e.target.value);if(!isSlack)setAck(false);}}/></Field>)}
        {scopeChanged && status.api_key_set && <p>Enter the key for the new Evolution server and instance before enabling this connection.</p>}
        {secrets[channel].map(([key,label])=><SecretInput key={key} name={key} label={label} tooltip={`Credential for this ${name} connection. Saved privately; leave unchanged to keep the current value.`}
            value={draft[key] || (!scopeChanged && status[`${key}_set`] ? {set:true} : '')} onChange={v=>update(key,v)}/>)}
        {!isSlack && mode===linked && <Field help="Confirm that you accept the risk for this dedicated WhatsApp number before enabling linked-device pairing." label="Acknowledge linked-device pairing risk"><Toggle role="checkbox"
            aria-label="Acknowledge linked-device pairing risk" checked={ack} onChange={e=>setAck(e.target.checked)}/></Field>}
        {!isSlack && mode===linked && <Field help="AVA answers only in your chat with yourself and in groups you pick, and signs every reply with its name." label="Use your own number"><Toggle role="checkbox"
            aria-label="Use your own number" checked={selfMode} onChange={e=>setSelfMode(e.target.checked)}/></Field>}
        <Field label={'Enable '+name} help={`Allow this installation to use the saved ${name} connection.`}><Toggle role="checkbox" aria-label={'Enable '+name} checked={enabled}
            onChange={e=>setEnabled(e.target.checked)}/></Field>
        {error && <p role="alert">{error}</p>}
        <Button disabled={busy || invalidTemplate || (enabled && (!available || (!isSlack && mode===linked && !ack)))} onClick={()=>void save()}>Save {name} settings</Button>
        {!isSlack && mode===linked && status.enabled && status.mode===linked && status.risk_acknowledged && ack && Object.keys(draft).length===0 && status.installation_epoch===null &&
            <PairingImage/>}
    </section>;
}
