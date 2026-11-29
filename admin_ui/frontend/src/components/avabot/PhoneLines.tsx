import axios from 'axios';
import {useEffect, useRef, useState} from 'react';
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
        throw new Error('AVA could not verify the line list. Refresh phone lines to try again.');
    }
    return {inventory:value,edit:null};
}

export default function PhoneLines({canName}:{canName:boolean}) {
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
                throw new Error('AVA could not confirm this name. Refresh phone lines and check the saved name before trying again.');
            }
        },
        acceptedValue:value=>accepted.current??value, invalidate:['changes'],
    });
    const inventory=form.value?.inventory;
    const edit=form.value?.edit;
    const change=(line:Line,name:string|null)=>form.setValue(old=>({
        ...old, edit:name===line.name || (name===null && !line.custom_name) ? null : {id:line.id,name},
    }));
    return <section className="space-y-3 rounded-lg border bg-card p-4" aria-labelledby="phone-lines-title">
        <div>
            <h2 ref={heading} tabIndex={-1} id="phone-lines-title" className="font-semibold">Phone lines</h2>
            <p className="text-xs text-muted-foreground">AVA uses these names when you ask about a line. Your phone system and call routing stay as configured.</p>
        </div>
        {form.loading && <p role="status">Checking phone lines…</p>}
        {inventory?.coverage==='unknown' && <p role="status">{inventory.reason || 'AVA could not verify the lines. Check local line access and refresh.'}</p>}
        {inventory?.coverage==='known' && !inventory.lines.length && <p>No outgoing phone lines were found.</p>}
        {inventory?.coverage==='known' && inventory.lines.length>0 && <>
            <p className="text-sm">This shows the outgoing registration reported by Asterisk. Make a test call to check incoming calls.</p>
            {canName && <ol className="list-decimal space-y-1 pl-5 text-sm">
                <li>Find the line you want to name.</li><li>Enter the name you use for it, then select Save Changes.</li>
                <li>Ask AVA whether that line is registered.</li>
            </ol>}
            <ul className="divide-y divide-border rounded-lg border border-border">{inventory.lines.map(line=>{
                const editing=edit?.id===line.id;
                const disabled=form.saving || form.loading || needsRefresh || (!!edit && !editing);
                return <li className="space-y-2 px-3 py-2.5" key={line.id}>
                    <p className="flex flex-wrap items-center gap-2 text-sm"><strong className="font-medium">{line.name}</strong>
                        <StatusBadge tone={tones[line.status] ?? 'neutral'}>{states[line.status] || 'Status unknown'}</StatusBadge></p>
                    {canName && <>
                        <div className="space-y-1"><div className="flex items-center gap-1"><label htmlFor={'line-'+line.id}>Name this line</label><HelpTooltip content="Operator-facing name for this outgoing line. Naming a line does not change its phone-system configuration."/></div>
                        <TextInput id={'line-'+line.id} aria-label={'Name this line — '+line.name}
                            value={editing ? edit!.name ?? line.default_name : line.name} disabled={disabled}
                            onChange={event=>change(line,event.target.value)}/></div>
                        {line.custom_name && <Button variant="secondary" disabled={disabled}
                            onClick={()=>change(line,null)}>Use default name ({line.default_name})</Button>}
                    </>}
                </li>;
            })}</ul>
        </>}
        {canName && inventory?.coverage==='known' && <SaveBar dirty={form.dirty} saving={form.saving}
            disabled={needsRefresh || !edit || edit.name!==null && !edit.name.trim()} error={form.error}
            lastResult={form.lastResult} onSave={()=>void form.save()} onReset={form.reset}/>}
        {form.error!=null && (!canName || inventory?.coverage!=='known') && <p role="alert">AVA could not load the line list. Check local line access and refresh phone lines.</p>}
        <Button variant="secondary" disabled={form.saving || form.loading || form.dirty && !needsRefresh}
            onClick={()=>void form.reload()}>Refresh phone lines</Button>
    </section>;
}
