import axios from 'axios';
import {useRef,useState} from 'react';
import {useSettingsForm} from '../../hooks/useSettingsForm';
import {Button,TextInput,Toggle} from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import {SaveBar} from '../ui/SaveBar';

const url='/api/chat/alert-settings';
const limits=[
    ['line_hold','Line outage hold (seconds)',1,3600,60],
    ['offline_hold','Extension offline hold (seconds)',1,3600,60],
    ['recovery_hold','Healthy recovery hold (seconds)',1,3600,60],
    ['failure_count','Distinct failed calls',1,100,3],
    ['failure_window','Failure window (seconds)',30,3600,300],
    ['wait_hold','Queue or transfer wait (seconds)',1,3600,60],
    ['volume_min','Minimum calls for a volume alert',1,10000,10],
    ['volume_ratio','Volume compared with the usual hour',1,100,3],
    ['baseline_samples','Comparable hours in the baseline',3,30,7],
    ['repeat_count','Calls from one verified caller',1,1000,5],
    ['repeat_window','Repeat-caller window (seconds)',60,3600,600],
] as const;
type Threshold=typeof limits[number][0];
const thresholdHelp: Record<Threshold, [string,string]> = {
    line_hold: ['seconds', 'How long a previously working phone line must stay down before AVA alerts you.'],
    offline_hold: ['seconds', 'How long a transfer phone must stay offline before AVA alerts you.'],
    recovery_hold: ['seconds', 'How long the phone must stay online before AVA reports recovery.'],
    failure_count: ['calls', 'How many different calls must fail at the same step.'],
    failure_window: ['seconds', 'How far back to look for calls that failed at the same step.'],
    wait_hold: ['seconds', 'How long someone can wait in a queue or for a transfer before AVA alerts you.'],
    volume_min: ['calls', 'The minimum hourly call count needed to check for unusual volume.'],
    volume_ratio: ['times the usual volume', 'How much higher the last complete hour must be than comparable hours.'],
    baseline_samples: ['hours', 'How many earlier days at the same local hour to use for comparison.'],
    repeat_count: ['calls', 'How many calls from the same known number trigger a warning.'],
    repeat_window: ['seconds', 'How far back to count calls from the same number.'],
};
type Snapshot={daily_status?:{state:string;reason:string;message:string};daily_time?:string|null;daily_timezone?:string;version:number;registration_reads:boolean;enabled:Record<string,boolean>;selected_extensions:string[];thresholds:Record<Threshold,number>;
    kinds:{id:string;label:string;available:boolean;guidance:string}[];eligible_extensions:{id:string;label:string}[];extensions_available:boolean};
function valid(value:Snapshot){return (!value.enabled.daily_all_is_well||/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(value.daily_time??''))&&(!value.selected_extensions.length||value.extensions_available&&value.selected_extensions.every(id=>value.eligible_extensions.some(row=>row.id===id)))&&limits.every(([key,,min,max])=>Number.isFinite(value.thresholds[key])&&value.thresholds[key]>=min&&value.thresholds[key]<=max&&(key==='volume_ratio'||Number.isInteger(value.thresholds[key])));}

export default function AlertSettings(){
    const accepted=useRef<Snapshot|undefined>(undefined);
    const [mustReload,setMustReload]=useState(false);
    const form=useSettingsForm<Snapshot>({
        load:async()=>{
            const {data}=await axios.get<Snapshot>(url);
            if(!Array.isArray(data.kinds)||!Array.isArray(data.eligible_extensions))throw new Error('Refresh alerts to load current settings.');
            setMustReload(false);return data;
        },
        canSave:value=>!mustReload&&valid(value),
        save:async value=>{
            try{
                accepted.current=(await axios.put<Snapshot>(url,{enabled:value.enabled,daily_time:value.daily_time??null,registration_reads:value.registration_reads,selected_extensions:value.selected_extensions,
                    thresholds:value.thresholds,expected:value.version})).data;
            }catch(error){
                setMustReload(true);
                const status=(error as {response?:{status?:number}})?.response?.status;
                throw new Error(status===409?'Alert settings changed. Refresh alerts and review the saved choices before editing again.':
                    'AVA could not confirm the change. Refresh alerts and review the saved choices before trying again.');
            }
        },
        acceptedValue:value=>accepted.current??value,
        invalidate:['changes','home'],
    });
    const value=form.value;
    return <section className="space-y-5 rounded-lg border bg-card p-4" aria-labelledby="operator-alert-settings">
        <h2 id="operator-alert-settings" className="text-lg font-semibold">Operator alert rules</h2>
        <p>Choose what AVA watches. Linked administrators can mute individual alerts in their delivery preferences.</p>
        <p>Changes take effect on the next check, usually within 10 seconds.</p>
        {form.loading&&<p role="status">Loading alerts…</p>}
        {!value&&form.error!=null&&<p role="alert">AVA could not read alert settings. Sign in as an administrator with configuration approval, then select Refresh alerts.</p>}
        {value&&<>
            <div>
                <div className="flex items-center gap-1"><label className="flex items-center gap-2">
                    <Toggle aria-label="Check outgoing phone lines" checked={value.registration_reads === true}
                        disabled={form.saving} onChange={event=>{
                            const enabled=event.target.checked;
                            form.setValue(old=>({...old,registration_reads:enabled}));
                        }}/>Check outgoing phone lines
                </label>
                <HelpTooltip ariaLabel="About outgoing phone line checks" content="Checks the configured outgoing connection. This does not test incoming calls. Default off unless installation setup enabled it."/></div>
                <p className="text-sm text-muted-foreground">Allow AVA to check whether this phone system’s outgoing lines are connected. Authorized operators can ask for the result in chat. Turn this on to supply evidence for line alerts and the daily check.</p>
            </div>
            {value.enabled.daily_all_is_well&&value.daily_status&&<p role="status" className="text-sm text-muted-foreground">{value.daily_status.message}</p>}
            <fieldset className="space-y-3" disabled={form.saving}>
                <legend className="font-semibold">Alert kinds</legend>
                {value.kinds.map(kind=><div key={kind.id}>
                    <div className="flex items-center gap-2"><label className="flex items-center gap-2"><Toggle aria-label={kind.label} disabled={!kind.available} checked={value.enabled[kind.id]===true}
                        onChange={event=>form.setValue(old=>({...old,enabled:{...old.enabled,[kind.id]:event.target.checked}}))}/>{kind.label}</label>
                    <HelpTooltip ariaLabel={'About '+kind.label} content={kind.guidance}/></div>
                    {!kind.available&&<p className="text-sm text-muted-foreground">Connect a source before enabling this alert.</p>}
                </div>)}
            </fieldset>
            <fieldset className="space-y-2" disabled={form.saving}>
                <legend className="font-semibold">Daily check schedule</legend>
                <div className="flex items-center gap-1"><label className="block">Daily check time
                    <TextInput aria-label="Daily check time" type="time" value={value.daily_time??''}
                        onChange={event=>form.setValue(old=>({...old,daily_time:event.target.value||null}))}/>
                </label><HelpTooltip content="Choose when the daily check runs in the installation time zone. AVA retries for five minutes and skips a time the clocks jump over."/></div>
                <p>Daily time is local to the installation ({value.daily_timezone??'server local time'}). New installations start at 09:00. AVA retries for five minutes and skips a time the clocks jump over.</p>
                <p>AVA only sends an all-clear after it can check current lines, transfer phones, call history and services. A missing reading keeps the result unknown.</p>
            </fieldset>
            <fieldset className="space-y-2" disabled={form.saving}>
                <legend className="font-semibold">Extensions to monitor</legend>
                <p>Choose specific transfer phones to limit monitoring. Clear every choice to follow changes to agent routes automatically.</p>
                {!value.extensions_available&&<p role="status">AVA cannot read eligible transfer extensions. Check Agents and refresh alerts before choosing an extension.</p>}
                {!value.selected_extensions.length&&<p>AVA automatically watches the phones your active agents can transfer to.</p>}
                {value.eligible_extensions.map(extension=><div key={extension.id} className="flex items-center gap-1"><label className="flex items-center gap-2" key={extension.id}>
                    <Toggle role="checkbox" aria-label={'Monitor '+extension.label} checked={value.selected_extensions.includes(extension.id)}
                        onChange={event=>form.setValue(old=>({...old,selected_extensions:event.target.checked?[...old.selected_extensions,extension.id]:old.selected_extensions.filter(id=>id!==extension.id)}))}/>{extension.label}
                </label><HelpTooltip content="Choose this transfer phone to include it in alert monitoring. Clear all choices to follow active agent routes automatically."/></div>)}
                {value.selected_extensions.filter(id=>!value.eligible_extensions.some(row=>row.id===id)).map(id=><div key={id} className="flex items-center gap-1"><label className="flex items-center gap-2" key={id}>
                    <Toggle role="checkbox" checked aria-label={'Remove unavailable extension '+id} onChange={()=>form.setValue(old=>({...old,selected_extensions:old.selected_extensions.filter(row=>row!==id)}))}/>
                    {value.extensions_available?`${id} is not currently an eligible transfer destination. Clear this choice before saving.`:`${id} is saved, but AVA cannot verify it right now. Check Agents and refresh alerts, or clear this choice.`}
                </label><HelpTooltip content="Keep or clear this saved extension choice. An unavailable destination must be cleared before saving."/></div>)}
            </fieldset>
            <fieldset className="grid gap-4 md:grid-cols-2" disabled={form.saving}>
                <legend className="font-semibold">Thresholds</legend>
                <p className="md:col-span-2">Limits for unavailable kinds can be prepared here, but saving a limit does not connect a missing source or enable that kind.</p>
                {limits.map(([key,label,min,max,defaultValue])=><div key={key}>
                    <div className="flex items-center gap-2"><label htmlFor={'alert-'+key}>{label}</label>
                        <HelpTooltip ariaLabel={'About '+label} content={thresholdHelp[key][1]+' Default '+defaultValue+' '+thresholdHelp[key][0]+'. Allowed range '+min+'–'+max+'.'}/>
                    </div>
                    <TextInput id={'alert-'+key} aria-label={label} type="number" min={min} max={max} step={key==='volume_ratio'?'0.1':'1'} value={value.thresholds[key]}
                        onChange={event=>form.setValue(old=>({...old,thresholds:{...old.thresholds,[key]:Number(event.target.value)}}))}/>
                </div>)}
            </fieldset>
            {!valid(value)&&<p role="alert">Choose a daily time when enabled, whole numbers within the displayed ranges and clear unavailable extension choices. The volume comparison may use a decimal.</p>}
            <SaveBar dirty={form.dirty} saving={form.saving} disabled={mustReload||!valid(value)} error={form.error} lastResult={form.lastResult}
                applyHint="Applies immediately" onSave={()=>void form.save()} onReset={form.reset}/>
            <a className="underline" href="/changes">Open Change History</a>
        </>}
        <Button variant="secondary" disabled={form.saving} onClick={()=>void form.reload()}>Refresh alerts</Button>
    </section>;
}
