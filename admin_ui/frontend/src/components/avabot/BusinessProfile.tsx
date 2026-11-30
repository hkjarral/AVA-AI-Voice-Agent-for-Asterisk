import axios from 'axios';
import { useRef } from 'react';
import { useSettingsForm } from '../../hooks/useSettingsForm';
import { Button, Field, Select, TextArea, TextInput } from '../ui';
import { SaveBar } from '../ui/SaveBar';

const url = '/api/chat/business-profile';
const fields = [
    {key:'bot_name', label:'Bot name', max:60, help:'The name used in the greeting. Leave blank to use AVA.'},
    {key:'business_name', label:'Business name', max:100, help:'The name operators should see in the greeting.'},
    {key:'description', label:'What the business does', max:300, help:'Describe the business in up to two lines so AVA can put questions in context.'},
    {key:'hours', label:'Opening hours', max:160, help:'List the days and times your business normally operates.'},
    {key:'time_zone', label:'Time zone', max:64, help:'Give the time zone used for the business hours, such as America/New_York.'},
    {key:'escalation_contact', label:'Escalation contact', max:100, help:'Name the team or role operators should contact when they need help.'},
    {key:'escalation_method', label:'How to escalate', max:180, help:'Describe how an operator can reach that contact. Saving this information does not contact anyone.'},
    {key:'tone', label:'Tone', help:'Choose how AVA greets operators and writes its replies. The default is neutral.'},
    {key:'language', label:'Business default language', max:60, help:'Used for groups, digests and alerts, and for anyone whose chat app language is unknown.'},
] as const;

/** `language_mode` is present on servers that support per-person reply languages. */
type Profile = Record<typeof fields[number]['key'],string> & {language_mode?: 'auto'|'fixed'};
type Tone = 'friendly'|'neutral'|'brief';
type Saved = {profile:Profile; version:string; templates:Record<Tone,[string,string]>; revision?:number};

function preview({profile,templates}:Saved) {
    const names:Record<string,string> = {name:profile.bot_name.trim() || 'AVA',business:profile.business_name.trim()};
    const tone = (profile.tone || 'neutral') as Tone;
    const template = templates[tone][names.business ? 1 : 0];
    return template.replace(/\{(name|business)\}/g, (_match, key:string) => names[key]);
}

export default function BusinessProfile() {
    const accepted = useRef<Saved | undefined>(undefined);
    const form = useSettingsForm<Saved>({
        invalidate: ['providers', 'pipelines', 'tools', 'agents', 'changes', 'home'],
        canSave: value=>value.profile.description.split('\n').length<=2,
        load: async () => (await axios.get<Saved>(url)).data,
        save: async ({version,profile}) => {
            try {
                const {data} = await axios.put<Saved>(url,{expected:version,profile});
                accepted.current = data;
                return {revision:data.revision};
            } catch (error) {
                const status = (error as {response?:{status?:number}})?.response?.status;
                if (status === 409) throw new Error('The business profile has changed. Load the saved profile to review the latest edit.');
                if (status === 422) throw new Error('Check your profile fields. Use plain text, at most two description lines, and leave out credentials.');
                throw new Error('AVA could not confirm the change. Load the saved profile before trying again.');
            }
        },
        acceptedValue: submitted => accepted.current ?? submitted,
    });
    const current = form.value;
    const longDescription = (current?.profile.description.split('\n').length ?? 0) > 2;
    function change(key:keyof Profile, value:string) {
        form.setValue(old => ({...old,profile:{...old.profile,[key]:value}}));
    }
    return <section className="space-y-4 rounded-lg border bg-card p-4" aria-labelledby="business-profile-title">
        <h2 id="business-profile-title" className="text-lg font-semibold">Business profile</h2>
        <p>These optional details are shared with your chosen assistant model for operator questions in chat and Ask AVA. Use information your operators can see. Leave out credentials and payment card numbers.</p>
        {form.loading && <p role="status">Loading business profile…</p>}
        {!current && form.error != null && <p role="alert">AVA could not read the business profile.</p>}
        {current && <>
            <div className="grid gap-4 md:grid-cols-2">
                {fields.map(field => <Field key={field.key} label={field.label} help={field.help}
                    error={field.key==='description' && longDescription ? 'Use up to two lines for the description.' : undefined}>
                    {field.key === 'tone'
                        ? <Select value={current.profile.tone} disabled={form.saving} onChange={event=>change('tone',event.target.value)}>
                            <option value="">Default (neutral)</option>
                            <option value="friendly">Friendly</option><option value="neutral">Neutral</option><option value="brief">Brief</option>
                        </Select>
                        : field.key === 'description'
                            ? <TextArea rows={2} maxLength={field.max} value={current.profile.description} disabled={form.saving}
                                onChange={event=>change(field.key,event.target.value)}/>
                            : <TextInput maxLength={field.max} value={current.profile[field.key]} disabled={form.saving}
                                onChange={event=>change(field.key,event.target.value)}/>}
                </Field>)}
            </div>
            {current.profile.language_mode !== undefined && <Field label="Reply language for each person"
                help="Auto: each person is answered in their chat app's language; Fixed: everyone gets the business default.">
                <Select value={current.profile.language_mode} disabled={form.saving}
                    onChange={event=>form.setValue(old=>({...old,profile:{...old.profile,language_mode:event.target.value as 'auto'|'fixed'}}))}>
                    <option value="auto">Auto · follows each chat app</option><option value="fixed">Fixed · business default</option>
                </Select></Field>}
            <div className="rounded-lg border bg-surface-2 p-3">
                <h3 className="text-sm font-medium">Greeting preview</h3>
                <p>{preview(current)}</p>
            </div>
            <SaveBar dirty={form.dirty} saving={form.saving} disabled={longDescription} error={form.error} lastResult={form.lastResult}
                onSave={()=>void form.save()} onReset={form.reset}/>
        </>}
        {form.error != null && <Button variant="secondary" disabled={form.loading || form.saving}
            onClick={()=>void form.reload()}>Load saved profile</Button>}
    </section>;
}
