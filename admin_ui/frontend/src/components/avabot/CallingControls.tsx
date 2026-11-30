import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import {useRef,useState} from 'react';
import {useSettingsForm} from '../../hooks/useSettingsForm';
import {Button,Select,TextInput} from '../ui';
import {SaveBar} from '../ui/SaveBar';
import CallingAttempts from './CallingAttempts';
import CallDraftReview from './CallDraftReview';

type Settings={id:number;timezone:string;window_start:string|null;window_end:string|null;daily_cap:number;outbound_agent_slug:string|null;
    ring_timeout_seconds:number;connected_cap_seconds:number;version:number};
type Snapshot={settings:Settings;suppressed:string[];suppressed_total?:number;eligible_agents?:{slug:string;name:string}[];accounts:{id:string;name:string;daily_cap:number}[]};
const url='/api/chat/calling';

export default function CallingControls(){
    const accepted=useRef<Snapshot|undefined>(undefined);
    const [number,setNumber]=useState('');
    const [dncError,setDncError]=useState('');
    const [dncBusy,setDncBusy]=useState(false);
    const form=useSettingsForm<Snapshot>({
        load:async()=>(await axios.get<Snapshot>(url)).data,
        canSave:value=>!!value.settings.window_start&&!!value.settings.window_end&&value.settings.window_start!==value.settings.window_end,
        save:async value=>{
            const {id:_,version,...settings}=value.settings;
            try{
                accepted.current=(await axios.put<Snapshot>(url,{...settings,expected:version,
                    account_caps:Object.fromEntries(value.accounts.map(account=>[account.id,account.daily_cap]))})).data;
            }catch{throw new Error('AVA could not confirm the change. Refresh Calling and review the saved limits before trying again.');}
        },
        acceptedValue:value=>accepted.current??value,
        invalidate:['changes'],
    });
    const value=form.value;
    function change(key:keyof Settings,next:string|number|null){
        form.setValue(old=>({...old,settings:{...old.settings,[key]:next}}));
    }
    async function suppress(next:string,remove=false){
        if(!value||form.dirty||form.saving||dncBusy)return;
        setDncBusy(true);setDncError('');
        try{
            await axios.put(url+'/suppression',{number:next,expected:value.settings.version,remove});
            setNumber('');await form.reload();
        }catch{setDncError('AVA could not confirm the do-not-call change. Refresh Calling and check the saved list before trying again.');}
        finally{setDncBusy(false);}
    }
    const draftId=new URLSearchParams(window.location.search).get('draft');
    const sectionTitle='text-sm font-semibold';
    return <div className="space-y-4">{draftId&&<CallDraftReview draftId={draftId}/>}<section className="space-y-5" aria-labelledby="calling-title">
        <h2 id="calling-title" className="flex items-center gap-1 text-base font-semibold">Calling controls<HelpTooltip ariaLabel="About calling controls" content="Defaults are 5 calls per account each day, 25 seconds to ring, and 180 connected seconds. These limits keep accidental use small while allowing a short conversation. Caller ID is fixed by the engine’s outbound configuration and cannot be supplied from chat."/></h2>
        {form.loading&&<p role="status">Loading Calling…</p>}
        {value&&<>
            {!value.settings.window_start&&<p role="status">Calling hours are not configured. 1. Confirm the time zone. 2. Set calling hours. 3. Save before requesting a call.</p>}
            <section aria-labelledby="calling-when" className="space-y-3">
                <h3 id="calling-when" className={sectionTitle}>When and how</h3>
                <div className="grid gap-4 md:grid-cols-2">
                    <div className="flex items-center gap-1"><label>Outbound agent<Select className="mt-1" aria-label="Outbound agent" value={value.settings.outbound_agent_slug??''} disabled={form.saving||dncBusy} onChange={e=>change('outbound_agent_slug',e.target.value||null)}><option value="">Select an eligible outbound agent</option>{(value.eligible_agents??[]).map(agent=><option key={agent.slug} value={agent.slug}>{agent.name}</option>)}</Select></label><HelpTooltip content="Choose an active agent other than the default. For outgoing calls, the agent must be set up only to check extensions, transfer calls, use the calendar and hang up. Select its transfer and calendar destinations in Agents."/></div>
                    <div className="flex items-center gap-1"><label>Time zone<TextInput className="mt-1" aria-label="Time zone" value={value.settings.timezone} disabled={form.saving||dncBusy} onChange={e=>change('timezone',e.target.value)}/></label><HelpTooltip content="Time zone used for calling hours and each account’s daily cap reset at midnight."/></div>
                    <div className="flex items-center gap-1"><label>Calling hours start<TextInput type="time" className="mt-1" aria-label="Calling hours start" value={value.settings.window_start??''} disabled={form.saving||dncBusy} onChange={e=>change('window_start',e.target.value||null)}/></label><HelpTooltip content="Earliest local time when calls may be placed. Calling hours apply every day in the saved time zone."/></div>
                    <div className="flex items-center gap-1"><label>Calling hours end<TextInput type="time" className="mt-1" aria-label="Calling hours end" value={value.settings.window_end??''} disabled={form.saving||dncBusy} onChange={e=>change('window_end',e.target.value||null)}/></label><HelpTooltip content="End of the daily calling window; an end earlier than the start continues into the next day."/></div>
                    {([['daily_cap','Default daily cap',1,50],['ring_timeout_seconds','Ring timeout (seconds)',5,60],['connected_cap_seconds','Connected-call limit (seconds)',15,600]] as const).map(([key,label,min,max])=><div key={key} className="flex items-center gap-1"><label key={key}>{label}<TextInput type="number" min={min} max={max} aria-label={label} className="mt-1" value={value.settings[key]} disabled={form.saving||dncBusy} onChange={e=>change(key,Number(e.target.value))}/></label><HelpTooltip content={key==='daily_cap'?'Default maximum calls per account each day.':key==='ring_timeout_seconds'?'Maximum time to wait for the destination to answer.':'Maximum connected time before the call ends.'}/></div>)}
                </div>
            </section>
            <section aria-labelledby="calling-who" className="space-y-3">
                <h3 id="calling-who" className={"flex items-center gap-1 "+sectionTitle}>Who may ask<HelpTooltip ariaLabel="About who may ask" content="An administrator can enable “Place calls from chat” for an operator in Users. The operator reviews and approves each call before AVA dials."/></h3>
                <p className="text-sm text-muted-foreground">Accounts allowed to request calls · <a className="underline" href="/users">Users</a></p>
                {!value.accounts.length&&<p className="text-sm">No one has permission to place calls from chat yet. Choose an operator in <a href="/users" className="underline">Users</a>.</p>}
                {value.accounts.map(account=><div key={account.id} className="flex items-center gap-1"><label className="block" key={account.id}>{account.name} daily cap<TextInput type="number" min={1} max={50} aria-label={account.name+' daily cap'} className="ml-2" value={account.daily_cap} disabled={form.saving||dncBusy} onChange={e=>form.setValue(old=>({...old,accounts:old.accounts.map(row=>row.id===account.id?{...row,daily_cap:Number(e.target.value)}:row)}))}/></label><HelpTooltip content="Maximum calls this account may request each day in the saved time zone."/></div>)}
                <SaveBar dirty={form.dirty} saving={form.saving} disabled={!value.settings.window_start||!value.settings.window_end||value.settings.window_start===value.settings.window_end} error={form.error} lastResult={form.lastResult} onSave={()=>void form.save()} onReset={form.reset}/>
            </section>
            <section aria-labelledby="calling-dnc" className="space-y-3">
                <h3 id="calling-dnc" className={"flex items-center gap-1 "+sectionTitle}>Do-not-call list<HelpTooltip ariaLabel="About the do-not-call list" content="AVA checks this system list before it dials. Save or discard changes to the calling limits before editing the list."/></h3>
                <div className="flex items-center gap-1"><label>Phone number<TextInput aria-label="Phone number" className="ml-2" value={number} onChange={e=>setNumber(e.target.value)} disabled={dncBusy}/></label><HelpTooltip content="Enter the phone number to add to or remove from the system do-not-call list."/></div>
                <div className="flex flex-wrap gap-2">
                    <Button disabled={!number||form.dirty||form.saving||dncBusy} onClick={()=>void suppress(number)}>Add to do-not-call</Button>
                    <Button variant="secondary" disabled={!number||form.dirty||form.saving||dncBusy} onClick={()=>void suppress(number,true)}>Remove from do-not-call</Button>
                </div>
                {!value.suppressed.length&&<p className="text-sm text-muted-foreground">Your do-not-call list is empty.</p>}
                <ul className="space-y-2">{value.suppressed.map(item=><li key={item}>{item} <Button variant="secondary" disabled={form.dirty||form.saving||dncBusy} onClick={()=>void suppress(item,true)}>Remove {item}</Button></li>)}</ul>
                {(value.suppressed_total??0)>value.suppressed.length&&<p className="text-sm">Showing the first {value.suppressed.length} of {value.suppressed_total} numbers. Enter a number above to manage it directly.</p>}
            </section>
        </>}
        {dncError&&<p role="alert">{dncError}</p>}
        {!value&&form.error!=null&&<p role="alert">Calling controls are unavailable. Refresh Calling before requesting a call.</p>}
        <Button variant="secondary" disabled={form.dirty||form.saving||dncBusy} onClick={()=>{setDncError('');void form.reload();}}>Refresh Calling</Button>
    </section><CallingAttempts/></div>;
}
