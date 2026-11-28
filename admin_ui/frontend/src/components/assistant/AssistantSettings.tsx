import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { ModelCheck } from './ModelCheck';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { useSettingsForm, type SaveResult } from '../../hooks/useSettingsForm';
import { Button, Field, Select, Toggle } from '../ui';
import { Modal } from '../ui/Modal';
import { SaveBar } from '../ui/SaveBar';

export type AssistantSelection = { enabled: boolean; provider: string | null };
type Settings = AssistantSelection & { providers: string[] };

export default function AssistantSettings({ onClose, onSave }: {
    onClose: () => void;
    onSave: (selection: AssistantSelection) => Promise<SaveResult>;
}) {
    const { confirm } = useConfirmDialog();
    const form = useSettingsForm<Settings>({
        load: async () => {
            const { data } = await axios.get<Settings>('/api/assistant/status');
            if (!Array.isArray(data.providers) || typeof data.enabled !== 'boolean') {
                throw new Error('Assistant settings are unavailable.');
            }
            return data;
        },
        canSave: value => !value.enabled || (!!value.provider && value.providers.includes(value.provider)),
        beforeSave: async value => !value.enabled || confirm({
            title: 'Allow Ask AVA to use this provider?',
            description: `${value.provider} can receive questions and permitted call or configuration data, including transcripts when authorized.`,
            confirmText: 'Allow provider',
        }),
        save: ({enabled, provider}) => onSave({enabled, provider}),
    });
    const value = form.value;
    async function close() {
        if (form.saving) return;
        if (!form.dirty || await confirm({ title: 'Discard changes?', description: 'Your unsaved Ask AVA settings will be discarded.', confirmText: 'Discard changes', variant: 'destructive' })) {
            onClose();
        }
    }
    return <Modal isOpen title="Ask AVA settings" busy={form.saving} onClose={()=>void close()}
        headerActions={value && <SaveBar dirty={form.dirty} saving={form.saving}
            disabled={value.enabled && !value.providers.includes(value.provider ?? '')} error={form.error} lastResult={form.lastResult}
            onSave={()=>void form.save()} onReset={form.reset}/>}>
        <p className="mb-4 text-sm text-muted-foreground">Ask AVA sends questions and permitted call or configuration data, including transcripts when authorized, to the chosen provider. Built-in call findings remain available when model use is off.</p>
        {form.loading ? <p role="status">Loading assistant settings…</p> : !value ? <div role="alert">Assistant settings are unavailable. <Button variant="secondary" onClick={()=>void form.reload()}>Retry</Button></div> :
            <fieldset disabled={form.saving} className="space-y-4">
                <div  className="flex items-center gap-1"><label className="flex items-center gap-2 text-sm font-medium">
                    <Toggle role="checkbox" checked={value.enabled} disabled={!value.enabled && !value.providers.length}
                        onChange={event => form.setValue({...value, enabled:event.target.checked})}/>Enable Ask AVA
                </label><HelpTooltip ariaLabel="Help for this setting" content="Allow operator questions through AVA using the selected text provider."/></div>
                <Field label="Text provider" help="Choose the configured text provider used for operator questions."><Select value={value.provider ?? ''} disabled={!value.enabled}
                    onChange={event => form.setValue({...value,provider:event.target.value || null})}>
                    <option value="">{value.providers.length ? 'Choose a provider' : 'No eligible provider'}</option>
                    {value.providers.map(name => <option key={name} value={name}>{name}</option>)}
                </Select></Field>
                {value.enabled && value.provider && !form.dirty && <ModelCheck provider={value.provider}/>}
                {!value.providers.length && <p className="text-sm">Configure a tool-capable text provider to enable Ask AVA.</p>}
                <p className="text-sm text-muted-foreground">Apply the saved configuration to the AI Engine to use a newly selected provider.</p>
            </fieldset>}
    </Modal>;
}
