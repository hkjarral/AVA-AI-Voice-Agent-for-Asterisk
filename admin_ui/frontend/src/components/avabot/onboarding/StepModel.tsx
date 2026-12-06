import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button, Field, Select, TextInput } from '../../ui';
import { SecretInput } from '../../ui/SecretInput';
import { focusRing } from '../../ui/fieldControl';
import {
    addKey, reuseKey, checkModel, defaultAgentTextProvider, detail, getAssistantStatus, httpStatus, listModels, restartOf, saveSelection,
    type Ineligible, type AddedKey, type ModelCheckResult, type ModelList, type ModelRow, type Restart,
} from '../../../api/avaBotOnboarding';
import { Choice, Foot, Line, StepTitle } from './parts';
import EngineRestart from '../../assistant/EngineRestart';

const VENDORS: [string, string, boolean][] = [
    ['openai', 'OpenAI', true], ['groq', 'Groq', true], ['deepseek', 'DeepSeek', true], ['openrouter', 'OpenRouter', true],
    ['xai', 'xAI', true], ['gemini', 'Gemini', true], ['other', 'Other (OpenAI-compatible URL)', true],
];
const NAMES: Record<string, string> = {openai: 'OpenAI', groq: 'Groq', deepseek: 'DeepSeek', openrouter: 'OpenRouter', xai: 'xAI',
    gemini: 'Gemini', google: 'Google', minimax: 'MiniMax', ollama: 'this server', local: 'this server'};
const vendorOf = (provider: string) => NAMES[provider.split('_')[0]] ?? provider;
const cardTitle = (provider: string) => vendorOf(provider) === 'this server' ? 'Local model on this server' : `Your ${vendorOf(provider)} key`;
const REASONS: Record<string, string> = {google: 'Not available for the assistant yet', realtime: 'Voice only', no_tools: 'Needs tool calls',
    unsupported_type: 'Not a text model', no_model: 'No model set for this key'};
/** Ids that are not chat models; hidden even when an older server still lists them. */
const NOT_CHAT = /transcribe|tts|whisper|embedding|realtime|audio|image|dall-e|moderation|sora/i;
const NOT_CHAT_NOTE = 'Not a chat model';
const isHidden = (row: ModelRow) => !!row.snapshot || !!row.retired || !!row.deprecated || NOT_CHAT.test(row.id);
const MODEL_ID = /^[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,255}$/;


type Check = {state: 'idle' | 'checking' | 'ok' | 'err'; result?: ModelCheckResult; failed?: boolean};

export default function StepModel({onDone}: {onDone: (skipped: boolean) => void}) {
    const [providers, setProviders] = useState<string[] | null>(null);
    const [ineligible, setIneligible] = useState<Ineligible[]>([]);
    const [loadFailed, setLoadFailed] = useState(false);
    const [provider, setProvider] = useState<string | null>(null);
    const [adding, setAdding] = useState(false);
    const [skipped, setSkipped] = useState(false);
    const [list, setList] = useState<ModelList | null>(null);
    const [listFailed, setListFailed] = useState(false);
    const [model, setModel] = useState('');
    const [custom, setCustom] = useState(false);
    const [showHidden, setShowHidden] = useState(false);
    const [customText, setCustomText] = useState('');
    const [check, setCheck] = useState<Check>({state: 'idle'});
    const [saving, setSaving] = useState(false);
    const [saveError, setSaveError] = useState('');
    const [restart, setRestart] = useState<Restart | null>(null);
    const [vendor, setVendor] = useState('openai');
    const [apiKey, setApiKey] = useState('');
    const [baseUrl, setBaseUrl] = useState('');
    const [keyError, setKeyError] = useState('');
    const [keyBusy, setKeyBusy] = useState(false);
    const [reusing, setReusing] = useState<string | null>(null);
    const [reuseError, setReuseError] = useState<{row: Ineligible; text: string} | null>(null);
    const checkSeq = useRef(0);

    const load = useCallback(async () => {
        setLoadFailed(false);
        try {
            const status = await getAssistantStatus();
            const eligible = Array.isArray(status?.providers) ? status.providers : [];
            setProviders(eligible);
            setIneligible(Array.isArray(status?.ineligible) ? status.ineligible.filter(row => typeof row?.provider === 'string') : []);
            if (status.provider && eligible.includes(status.provider)) { setProvider(old => old ?? status.provider); return; }
            // No assistant provider yet: start from the default agent's text provider when it qualifies.
            const preferred = await defaultAgentTextProvider().catch(() => null);
            const match = [preferred, preferred + '_llm'].find(key => key && eligible.includes(key));
            if (match) setProvider(old => old ?? match);
        } catch { setLoadFailed(true); }
    }, []);
    useEffect(() => { void load(); }, [load]);

    const loadModels = useCallback(async (key: string, signal?: AbortSignal) => {
        setList(null); setListFailed(false);
        try { const data = await listModels(key, signal); if (!signal?.aborted) setList(data); }
        catch { if (!signal?.aborted) setListFailed(true); }
    }, []);
    useEffect(() => {
        if (!provider) return;
        const abort = new AbortController();
        setModel(''); setCustom(false); setShowHidden(false); setCheck({state: 'idle'}); setSaveError('');
        void loadModels(provider, abort.signal);
        return () => abort.abort();
    }, [provider, loadModels]);

    async function pick(id: string) {
        if (!provider || !MODEL_ID.test(id)) return;
        const seq = ++checkSeq.current;
        setModel(id); setSaveError(''); setCheck({state: 'checking'});
        try {
            const result = await checkModel(provider, id);
            if (seq === checkSeq.current) setCheck({state: result?.ok ? 'ok' : 'err', result});
        } catch { if (seq === checkSeq.current) setCheck({state: 'err', failed: true}); }
    }
    function another() { checkSeq.current++; setModel(''); setCustom(false); setCustomText(''); setCheck({state: 'idle'}); setSaveError(''); }

    async function save() {
        if (!provider) return;
        setSaving(true); setSaveError('');
        try {
            const result = await saveSelection(true, provider, model);
            const queued = restartOf(result);
            if (queued?.required && queued.started === false) setRestart(queued);
            else onDone(false);
        } catch (error) {
            setSaveError(httpStatus(error) === 409 ? 'This model is not offered to this key.' : 'AVA could not save the model.');
        } finally { setSaving(false); }
    }

    function added(entry: AddedKey) {
        setProviders(old => old?.includes(entry.provider) ? old : [...(old ?? []), entry.provider]);
        setAdding(false); setSkipped(false); setProvider(entry.provider); setRestart(entry.restart?.required ? entry.restart : null);
    }
    async function reuse(row: Ineligible) {
        if (!row.reuse_as || !row.reuse_from) return;
        setReusing(row.provider); setReuseError(null);
        try { added(await reuseKey(row.reuse_as, row.reuse_from)); }
        catch (error) { setReuseError({row, text: detail(error) === 'key_rejected' ? `Key rejected by ${vendorOf(row.reuse_as)}.` : 'AVA could not use this key for the assistant.'}); }
        finally { setReusing(null); }
    }
    async function submitKey() {
        setKeyBusy(true); setKeyError('');
        try {
            const entry = await addKey(vendor, apiKey, vendor === 'other' ? baseUrl.trim() : null);
            setApiKey('');
            added(entry);
        } catch (error) {
            const label = VENDORS.find(row => row[0] === vendor)?.[1] ?? 'the vendor';
            setKeyError(detail(error) === 'key_rejected' ? `Key rejected by ${label}.` : 'AVA could not save this key.');
        } finally { setKeyBusy(false); }
    }

    const vendorName = provider ? vendorOf(provider) : '';
    const visible = list?.models.filter(row => !isHidden(row)) ?? [];
    const hidden = list?.models.filter(isHidden) ?? [];
    // A Groq key without tool calls can still be picked: saving it turns tool calls on (see the note under its models).
    const toolless = ineligible.filter(row => row.reason === 'no_tools' && row.provider === 'groq_llm').map(row => row.provider);
    const ready = !!provider && !adding && check.state === 'ok' && !!model;
    const message = check.result?.error?.message;
    return <div>
        <StepTitle title="What should AVA think with?" lead="Pick a key you already saved, then the model."/>
        {loadFailed && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void load()}>Try again</Button>}>AVA could not read its saved keys.</Line>}
        {providers && <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
            {[...providers, ...toolless].map(key => <Choice key={key} selected={provider === key && !adding && !skipped} title={cardTitle(key)}
                onSelect={() => { setAdding(false); setSkipped(false); setProvider(key); }}>Saved under Providers · {key}</Choice>)}
            {ineligible.filter(row => !toolless.includes(row.provider)).map(row => <div key={row.provider} className="flex flex-col gap-1.5">
                <Choice disabled selected={false} onSelect={() => undefined} title={cardTitle(row.provider)}
                    note={REASONS[row.reason] ?? 'Not available for the assistant'}>Saved under Providers · {row.provider}</Choice>
                {row.reuse_as && row.reuse_from && <Button size="sm" variant="secondary" className="self-start" loading={reusing === row.provider}
                    disabled={reusing !== null} aria-label={'Use ' + row.provider + ' for the assistant'} onClick={() => void reuse(row)}>Use for the assistant</Button>}
            </div>)}
            <Choice selected={adding} title="+ Add a key" onSelect={() => { setAdding(true); setSkipped(false); }}>
                OpenAI · Groq · DeepSeek · OpenRouter · xAI · Gemini · any OpenAI-compatible endpoint</Choice>
        </div>}
        {reuseError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void reuse(reuseError.row)}>Try again</Button>}>{reuseError.text}</Line>}
        {providers?.length === 0 && !adding && <p className="mt-3 text-sm text-muted-foreground">No saved key can be used yet. Add one, or skip for now.</p>}
        {adding && <div className="mt-4 space-y-3 rounded-lg border bg-surface-1 p-4">
            <div className="flex flex-wrap items-end gap-3">
                <Field label="Vendor" help="The company that issued the key."><Select value={vendor} onChange={e => { setVendor(e.target.value); setKeyError(''); }}>
                    {VENDORS.map(([id, label, available]) => <option key={id} value={id} disabled={!available}>{label}</option>)}
                </Select></Field>
                <div className="min-w-[14rem] flex-1"><SecretInput name="assistant_api_key" label="API key" value={apiKey} onChange={setApiKey}
                    tooltip="Saved privately under Providers and never shown again."/></div>
                {vendor === 'other' && <Field label="Base URL" help="The OpenAI-compatible address, such as https://llm.example.com/v1.">
                    <TextInput value={baseUrl} onChange={e => setBaseUrl(e.target.value)} placeholder="https://api.example.com/v1"/></Field>}
                <Button variant="secondary" loading={keyBusy} disabled={!apiKey || (vendor === 'other' && !/^https?:\/\/\S+$/.test(baseUrl.trim()))}
                    onClick={() => void submitKey()}>Check key</Button>
            </div>
            {keyError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => { setApiKey(''); setKeyError(''); }}>Try again</Button>}>{keyError}</Line>}
        </div>}
        {provider && !adding && !skipped && <div className="mt-4 rounded-lg border bg-surface-1 p-4">
            {!list && !listFailed && <Line tone="wait">Asking {vendorName} which models this key can use…</Line>}
            {listFailed && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void loadModels(provider)}>Try again</Button>}>Could not list the models for this key.</Line>}
            {list && <>
                <p className="text-sm font-medium">{cardTitle(provider)}: {visible.length} model{visible.length === 1 ? '' : 's'} <span className="font-normal text-muted-foreground">· pick one</span></p>
                {list.source === 'static' && <p className="mt-1 text-xs text-muted-foreground">Could not reach {vendorName}; showing known models.</p>}
                {provider.startsWith('groq') && <p className="mt-1 text-xs text-muted-foreground">Turns on tool calls for this key, also on calls; AVA restarts its engine.</p>}
                <div role="radiogroup" aria-label="Model" className="mt-2 space-y-1.5">
                    {(showHidden ? [...visible, ...hidden] : visible).map(row => {
                        const reason = row.retired || row.deprecated ? 'Retired by the vendor' : NOT_CHAT.test(row.id) ? NOT_CHAT_NOTE : row.tools === false ? 'Cannot use tools' : '';
                        const older = isHidden(row);
                        const chosen = !custom && model === row.id;
                        return <button key={row.id} type="button" role="radio" aria-checked={chosen} disabled={!!reason}
                            onClick={() => { setCustom(false); void pick(row.id); }}
                            className={'flex w-full flex-wrap items-center gap-x-4 gap-y-1 rounded-md border px-3 py-2 text-left disabled:cursor-not-allowed disabled:opacity-55 ' + focusRing + ' ' +
                                (chosen ? 'border-brand-text bg-brand-muted' : 'border-border bg-background hover:bg-surface-2')}>
                            <span className={'min-w-[12rem] font-mono text-xs' + (older ? ' text-muted-foreground' : '')}>{row.id}</span>
                            <span className="text-xs text-muted-foreground">{reason || row.note || (row.snapshot ? 'Dated version' : '')}</span>
                        </button>;
                    })}
                    {hidden.length > 0 && !showHidden && <button type="button" className={'text-xs underline ' + focusRing} onClick={() => setShowHidden(true)}>
                        Show {hidden.length} more (older and dated versions)</button>}
                    <button type="button" role="radio" aria-checked={custom} onClick={() => { another(); setCustom(true); }}
                        className={'flex w-full items-center gap-4 rounded-md border px-3 py-2 text-left ' + focusRing + ' ' + (custom ? 'border-brand-text bg-brand-muted' : 'border-border bg-background hover:bg-surface-2')}>
                        <span className="min-w-[12rem] text-xs">Another model</span><span className="text-xs text-muted-foreground">Type a model name the list does not show</span>
                    </button>
                </div>
                {custom && <Field className="mt-3 space-y-2" label="Exact model name" help="AVA checks the name with your key when you leave the field."
                    error={customText && !MODEL_ID.test(customText.trim()) ? 'Use letters, digits and . _ / : @ + - only.' : undefined}>
                    <TextInput value={customText} onChange={e => setCustomText(e.target.value)} onBlur={() => { if (customText.trim() !== model) void pick(customText.trim()); }}/>
                </Field>}
            </>}
            {check.state === 'checking' && <Line tone="wait">Asking {model} a test question…</Line>}
            {check.state === 'ok' && <Line tone="ok">{model} is ready{check.result?.latency_ms != null ? ` · answered in ${(check.result.latency_ms / 1000).toFixed(1)} s` : ''}.</Line>}
            {check.state === 'err' && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={check.failed ? () => void pick(model) : another}>
                {check.failed ? 'Try again' : 'Try another model'}</Button>}>
                {check.failed ? 'The check did not finish.' : check.result?.error?.code === 'not_listed' || check.result?.listed === false ? 'Not offered to this key.' : message || 'This model did not pass the check.'}
            </Line>}
            {saveError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={saveError.startsWith('This') ? another : () => void save()}>
                {saveError.startsWith('This') ? 'Try another model' : 'Try again'}</Button>}>{saveError}</Line>}
        </div>}
        {restart && <EngineRestart restart={restart} action={ready && <Button size="sm" variant="secondary" onClick={() => onDone(false)}>Continue anyway</Button>}/>}
        <p className="mt-4 text-xs text-muted-foreground">
            <button type="button" className={'underline ' + focusRing} onClick={() => { setSkipped(true); setAdding(false); }}>Skip for now</button>
            {skipped ? ' · AVA answers with built-in call findings only until you pick a model.' : ' · change it later under '}
            {!skipped && <Link className="underline" to="/providers">Providers</Link>}
        </p>
        <Foot status={ready ? 'Ready.' : skipped ? 'Skipped for now.' : 'Choose a model to continue, or skip.'}>
            <Button loading={saving} disabled={!ready && !skipped} onClick={() => skipped ? onDone(true) : void save()}>Continue</Button>
        </Foot>
    </div>;
}
