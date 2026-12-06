import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { ModelCheck } from './ModelCheck';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { useSettingsForm, type SaveResult } from '../../hooks/useSettingsForm';
import { Button, Field, Select, Toggle } from '../ui';
import { Modal } from '../ui/Modal';
import { SaveBar } from '../ui/SaveBar';
import { useEffect, useState } from 'react';
import { httpStatus, listModels, restartLine, restartOf, saveSelection, type ModelRow, type Restart } from '../../api/avaBotOnboarding';
import EngineRestart from './EngineRestart';
import { notify } from '../ui/notify';

export type AssistantSelection = { enabled: boolean; provider: string | null };
/** `model` is the override (null = the provider's own model); `supportsModel` marks a server with the selection API. */
type Settings = AssistantSelection & { providers: string[]; model: string | null; entryModel: string | null; supportsModel: boolean };

export default function AssistantSettings({ onClose, onSave }: {
    onClose: () => void;
    onSave: (selection: AssistantSelection) => Promise<SaveResult>;
}) {
    const { confirm } = useConfirmDialog();
    const [restart, setRestart] = useState<Restart | null>(null);
    const form = useSettingsForm<Settings>({
        load: async () => {
            const { data } = await axios.get<AssistantSelection & {providers: string[]; model?: string | null; model_override?: boolean}>('/api/assistant/status');
            if (!Array.isArray(data.providers) || typeof data.enabled !== 'boolean') {
                throw new Error('Assistant settings are unavailable.');
            }
            const supportsModel = typeof data.model_override === 'boolean';
            return {enabled: data.enabled, provider: data.provider, providers: data.providers, supportsModel,
                model: supportsModel && data.model_override ? data.model ?? null : null, entryModel: supportsModel && !data.model_override ? data.model ?? null : null};
        },
        canSave: value => !value.enabled || (!!value.provider && value.providers.includes(value.provider)),
        beforeSave: async value => !value.enabled || confirm({
            title: 'Allow Ask AVA to use this provider?',
            description: `${value.provider} can receive questions and permitted call or configuration data, including transcripts when authorized.`,
            confirmText: 'Allow provider',
        }),
        save: async ({enabled, provider, model, supportsModel}) => {
            if (!supportsModel) return onSave({enabled, provider});
            setRestart(null);
            try {
                const queued = restartOf(await saveSelection(enabled, provider, model));
                if (queued?.required) { setRestart(queued); notify('info', restartLine(queued)); }
                return {};
            }
            catch (error) {
                throw new Error(httpStatus(error) === 409 ? 'This model is not offered to this key. Pick another model.' : 'AVA could not save the Ask AVA settings.');
            }
        },
    });
    const value = form.value;
    const [models, setModels] = useState<ModelRow[]>([]);
    const modelProvider = value?.supportsModel && value.enabled ? value.provider : null;
    useEffect(() => {
        setModels([]);
        if (!modelProvider) return;
        const abort = new AbortController();
        listModels(modelProvider, abort.signal).then(list => { if (!abort.signal.aborted) setModels(list.models); }).catch(() => undefined);
        return () => abort.abort();
    }, [modelProvider]);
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
                    onChange={event => form.setValue({...value,provider:event.target.value || null,model:null})}>
                    <option value="">{value.providers.length ? 'Choose a provider' : 'No eligible provider'}</option>
                    {value.providers.map(name => <option key={name} value={name}>{name}</option>)}
                </Select></Field>
                {value.supportsModel && <Field label="Model" help="The model Ask AVA uses with this provider. Provider default keeps the model saved with the key.">
                    <Select value={value.model ?? ''} disabled={!value.enabled || !value.provider}
                        onChange={event => form.setValue({...value, model: event.target.value || null})}>
                        <option value="">{value.entryModel && !form.dirty ? `Provider default (${value.entryModel})` : 'Provider default'}</option>
                        {value.model && !models.some(row => row.id === value.model) && <option value={value.model}>{value.model}</option>}
                        {models.map(row => <option key={row.id} value={row.id} disabled={row.deprecated || row.tools === false}>
                            {row.id}{row.note ? ' · ' + row.note : row.deprecated ? ' · retired' : row.tools === false ? ' · cannot use tools' : ''}</option>)}
                    </Select></Field>}
                {value.enabled && value.provider && !form.dirty && <ModelCheck provider={value.provider}/>}
                {restart && <EngineRestart restart={restart}/>}
                {!value.providers.length && <p className="text-sm">Configure a tool-capable text provider to enable Ask AVA.</p>}
                <p className="text-sm text-muted-foreground">Apply the saved configuration to the AI Engine to use a newly selected provider.</p>
            </fieldset>}
    </Modal>;
}
