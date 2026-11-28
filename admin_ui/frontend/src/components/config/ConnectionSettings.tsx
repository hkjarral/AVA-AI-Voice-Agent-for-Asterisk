import {useState} from 'react';
import axios from 'axios';
import {Button, Field, TextInput} from '../ui';
import {Modal} from '../ui/Modal';
import {SecretInput} from '../ui/SecretInput';
import {SaveBar} from '../ui/SaveBar';
import {settingsSaveResult} from '../../hooks/settingsSaveResult';
import {useSettingsForm} from '../../hooks/useSettingsForm';
import {useConfirmDialog} from '../../hooks/useConfirmDialog';
import {envString, hasEnvValue, isSecretMarker, type EnvValue} from '../../utils/envValue';
import {ariFields, ariStorageKey, providerKeyFields} from './connectionFields';

type Props = {preservesSectionNavigation?:boolean;kind:'asterisk'|'providers'; providers?:Record<string,unknown>; buttonLabel?:string};
type Draft = {saved:Record<string,EnvValue>; storage:Record<string,string>; edits:Record<string,string>};
export function ConnectionSettings(props:Props) {
    const [open,setOpen] = useState(false);
    return <><Button variant="secondary" onClick={()=>setOpen(true)}>{props.buttonLabel ?? (props.kind === 'asterisk' ? 'Edit ARI connection' : 'Manage provider API keys')}</Button>
        {open && <ConnectionEditor {...props} close={()=>setOpen(false)}/>}</>;
}

function ConnectionEditor({kind, providers, close, preservesSectionNavigation=false}:Props & {close:()=>void}) {
    const {confirm} = useConfirmDialog();
    const fields = kind === 'asterisk' ? ariFields : providerKeyFields(providers);
    const secret = (key:string,value?:EnvValue) => kind === 'providers' || key === 'ASTERISK_ARI_PASSWORD' || isSecretMarker(value);
    const form = useSettingsForm<Draft>({
        preservesSectionNavigation,
        load: async()=>{
            const {data} = await axios.get('/api/config/env');
            if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Environment unavailable.');
            const storage = Object.fromEntries(Object.keys(fields).map(key=>[key,kind === 'asterisk' ? ariStorageKey(key,data) : key]));
            const saved = Object.fromEntries(Object.entries(storage).map(([key,binding])=>{
                const value=data[binding];
                return [key,secret(key,value) ? {set:hasEnvValue(value)} : envString(value)];
            }));
            return {saved,storage,edits:{}};
        },
        save: async draft=>settingsSaveResult((await axios.post('/api/config/env',Object.fromEntries(Object.entries(draft.edits).map(([key,value])=>[draft.storage[key],value])))).data),
        acceptedValue: ({saved,edits,storage})=>({storage,saved:{...saved,...Object.fromEntries(Object.entries(edits).map(([key,value])=>[key,secret(key,saved[key]) ? {set:!!value} : value]))}, edits:{}}),
        invalidate:['changes','home','env','provider-health'],
    });
    function change(key:string,value:string) {
        form.setValue(draft=>{
            const edits={...draft.edits};
            if (!secret(key,draft.saved[key]) && value===envString(draft.saved[key])) delete edits[key]; else edits[key]=value;
            return {...draft,edits};
        });
    }
    async function requestClose() {
        if (!form.saving && (!form.dirty || await confirm({title:'Discard changes?',description:'Your unsaved connection settings will be discarded.',confirmText:'Discard changes',variant:'destructive'}))) close();
    }
    return <Modal isOpen busy={form.saving} title={kind === 'asterisk' ? 'ARI connection' : 'Provider API keys'} onClose={()=>void requestClose()}
        headerActions={form.value && <SaveBar dirty={form.dirty} saving={form.saving} error={form.error} lastResult={form.lastResult} onSave={()=>void form.save()} onReset={form.reset}/>}>
        {form.loading ? <p role="status">Loading connection settings…</p> : !form.value ? <div role="alert">Connection settings are unavailable. <Button onClick={()=>void form.reload()}>Retry</Button></div> :
            <fieldset disabled={form.saving} className="grid gap-4 md:grid-cols-2">
                {Object.entries(fields).map(([key,label])=>{
                    const saved=form.value!.saved[key];
                    const value=form.value!.edits[key] ?? saved;
                    return secret(key,saved) ? <SecretInput key={key} name={key} label={label} value={value} onChange={v=>change(key,v)}/> :
                        <Field key={key} label={label} help="Saved connection value. Changes are written only when you choose Save Changes."><TextInput name={key} type={key==='ASTERISK_ARI_PORT' ? 'number' : 'text'} value={envString(value)} placeholder={key==='ASTERISK_ARI_PORT' ? '8088' : undefined} onChange={e=>change(key,e.target.value)}/></Field>;
                })}
            </fieldset>}
    </Modal>;
}
