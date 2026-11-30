import axios from 'axios';
import {useEffect, useRef, useState, type ReactNode} from 'react';
import {useSettingsForm} from '../../hooks/useSettingsForm';
import {Button, StatusBadge, TextInput, type BadgeTone} from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import {SaveBar} from '../ui/SaveBar';

const api = '/api/chat/phone-lines';
type Line = {id:string; name:string; default_name:string; custom_name:boolean; status:string};
type Inventory = {version:number; coverage:'known'|'unknown'; reason:string|null; lines:Line[]};
type Draft = {inventory:Inventory; edit:{id:string; name:string|null}|null};
const states:Record<string,string> = {
    registered:'Registered with the provider', unregistered:'Registration inactive', rejected:'Registration rejected', stopped:'Registration stopped',
};
const tones:Record<string,BadgeTone> = {registered:'completed', rejected:'failed', unregistered:'abandoned', stopped:'abandoned'};

function draft(value:Inventory):Draft {
    if (!value || !Number.isSafeInteger(value.version) || !['known','unknown'].includes(value.coverage) ||
        !Array.isArray(value.lines) || value.lines.some(line=>!line || !/^[a-f0-9]{24}$/.test(line.id) ||
            typeof line.name!=='string' || typeof line.default_name!=='string')) {
        throw new Error('AVA could not verify the line list. Refresh trunks to try again.');
    }
    return {inventory:value,edit:null};
}

export default function PhoneLines({canName, toggle, alertsOn}:{canName:boolean;
    /** The trunk-check switch, drawn under the heading. */
    toggle?:ReactNode;
    /** Saved Trunk down alert state for every trunk; null when unknown. */
    alertsOn?:boolean|null}) {
    const heading=useRef<HTMLHeadingElement>(null);
    useEffect(()=>{
        if (window.location.hash.toLowerCase()==='#phone-lines') heading.current?.focus();
    },[]);
    const [needsRefresh, setNeedsRefresh] = useState(false);
    const accepted=useRef<Draft|null>(null);
    const form=useSettingsForm<Draft>({
        load:async()=>{
            setNeedsRefresh(true);
            const result=draft((await axios.get<Inventory>(api)).data);
            setNeedsRefresh(false);
            return result;
        },
        canSave:value=>canName && !needsRefresh && value.inventory.coverage==='known' &&
            !!value.edit && (value.edit.name===null || !!value.edit.name.trim()),
        save:async value=>{
            if (!canName || !value.edit || needsRefresh) return;
            try {
                const response=await axios.put<Inventory>(api+'/'+value.edit.id+'/name',{
                    expected:value.inventory.version,name:value.edit.name?.trim() ?? null,
                });
                accepted.current=draft(response.data);
            } catch (error) {
                if ((error as {response?:{status:number}})?.response?.status===422) {
                    throw new Error('Choose a short, single-line name without private details.');
                }
                setNeedsRefresh(true);
                throw new Error('AVA could not confirm this name. Refresh trunks and check the saved name before trying again.');
            }
        },
        acceptedValue:value=>accepted.current??value, invalidate:['changes'],
    });
    const inventory=form.value?.inventory;
    const edit=form.value?.edit;
    const change=(line:Line,name:string|null)=>form.setValue(old=>({
        ...old, edit:name===line.name || (name===null && !line.custom_name) ? null : {id:line.id,name},
    }));
    const cell='px-3 py-2 align-middle';
    return <section className="space-y-3 rounded-lg border bg-card p-4" aria-labelledby="phone-lines-title">
        <h2 ref={heading} tabIndex={-1} id="phone-lines-title" className="flex items-center gap-1 text-base font-semibold">Trunks
            <HelpTooltip ariaLabel="About trunks" content="AVA uses these names when you ask about a trunk. Your phone system and call routing stay as configured. The state is the outgoing registration reported by Asterisk; make a test call to check incoming calls."/></h2>
        {toggle}
        {form.loading && <p role="status">Checking trunks…</p>}
        {inventory?.coverage==='unknown' && <p role="status">{inventory.reason || 'AVA could not verify the trunks. Check local trunk access and refresh.'}</p>}
        {inventory?.coverage==='known' && !inventory.lines.length && <p>No outgoing trunks were found.</p>}
        {inventory?.coverage==='known' && inventory.lines.length>0 && <>
            <p className="text-xs text-muted-foreground">Make a test call to check incoming calls.</p>
            <div className="overflow-x-auto rounded-lg border border-border"><table className="w-full text-sm">
                <thead className="bg-surface-2 text-left text-xs text-muted-foreground"><tr>
                    <th scope="col" className={cell}>Trunk</th><th scope="col" className={cell}>Name</th>
                    <th scope="col" className={cell}>State</th><th scope="col" className={cell}>Alerts</th>
                </tr></thead>
                <tbody className="divide-y divide-border">{inventory.lines.map(line=>{
                    const editing=edit?.id===line.id;
                    const disabled=form.saving || form.loading || needsRefresh || (!!edit && !editing);
                    return <tr key={line.id}>
                        <td className={cell+' font-mono text-xs'}>{line.default_name}</td>
                        <td className={cell}>{canName ? <div className="flex flex-wrap items-center gap-2">
                            <HelpTooltip ariaLabel={'Help for naming '+line.name} content="Operator-facing name for this outgoing trunk. Naming a trunk does not change its phone-system configuration."/>
                            <TextInput id={'line-'+line.id} aria-label={'Name this line — '+line.name} className="w-40"
                                value={editing ? edit!.name ?? line.default_name : line.name} disabled={disabled}
                                onChange={event=>change(line,event.target.value)}/>
                            {line.custom_name && <Button size="sm" variant="secondary" disabled={disabled}
                                onClick={()=>change(line,null)}>Use default name ({line.default_name})</Button>}
                        </div> : <strong className="font-medium">{line.name}</strong>}</td>
                        <td className={cell}><StatusBadge tone={tones[line.status] ?? 'neutral'}>{states[line.status] || 'Status unknown'}</StatusBadge></td>
                        <td className={cell+' text-xs text-muted-foreground'}>{alertsOn==null ? '—' : alertsOn ? 'Trunk down on' : 'Off'}</td>
                    </tr>;
                })}</tbody>
            </table></div>
        </>}
        {canName && inventory?.coverage==='known' && <SaveBar dirty={form.dirty} saving={form.saving}
            disabled={needsRefresh || !edit || edit.name!==null && !edit.name.trim()} error={form.error}
            lastResult={form.lastResult} onSave={()=>void form.save()} onReset={form.reset}/>}
        {form.error!=null && (!canName || inventory?.coverage!=='known') && <p role="alert">AVA could not load the trunk list. Check local trunk access and refresh trunks.</p>}
        <Button size="sm" variant="secondary" disabled={form.saving || form.loading || form.dirty && !needsRefresh}
            onClick={()=>void form.reload()}>Refresh trunks</Button>
    </section>;
}
