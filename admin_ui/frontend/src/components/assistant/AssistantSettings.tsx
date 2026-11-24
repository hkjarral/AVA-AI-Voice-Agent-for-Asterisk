import { useEffect, useState } from 'react';
import axios from 'axios';
import { ConfigCard } from '../ui/ConfigCard';
import { FormLabel } from '../ui/FormComponents';

type Selection = { enabled: boolean; provider: string | null };
type Settings = Selection & { providers: string[] };

export default function AssistantSettings({ onSave }: { onSave: (selection: Selection) => Promise<boolean> }) {
    const [stored, setStored] = useState<Settings | null>(null);
    const [enabled, setEnabled] = useState(false);
    const [provider, setProvider] = useState('');
    const [error, setError] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const [saving, setSaving] = useState(false);
    useEffect(() => {
        const controller = new AbortController();
        setError(false);
        axios.get<Settings>('/api/assistant/status', {signal: controller.signal}).then(({data}) => {
            if (controller.signal.aborted) return;
            if (!Array.isArray(data.providers)) throw new Error('Provider list unavailable');
            setStored(data);
            setEnabled(data.enabled);
            setProvider(data.provider ?? data.providers[0] ?? '');
        }).catch(() => { if (!controller.signal.aborted) setError(true); });
        return () => controller.abort();
    }, [attempt]);
    const dirty = stored && (stored.enabled !== enabled || (enabled && stored.provider !== provider));
    return <ConfigCard title="Ask AVA">
        <p className="mb-3 text-sm text-muted-foreground">
            Ask AVA sends questions and permitted call or configuration data, including transcripts when authorized, to the chosen provider.
        </p>
        {error ? <div role="alert">Assistant settings are unavailable. <button type="button" onClick={() => setAttempt(n => n + 1)}>Retry</button></div> :
            !stored ? <span role="status">Loading assistant settings…</span> :
            <form onSubmit={async event => {
                event.preventDefault();
                if (!dirty || saving || (enabled && !provider)) return;
                setSaving(true);
                const selection = { enabled, provider: provider || null };
                try {
                    if (await onSave(selection)) setStored({...stored, ...selection});
                } finally { setSaving(false); }
            }} className="space-y-3">
                <label className="flex items-center gap-2 text-sm font-medium">
                    <input type="checkbox" checked={enabled} disabled={saving || (!enabled && !stored.providers.length)}
                        onChange={event => setEnabled(event.target.checked)} />Enable Ask AVA
                </label>
                <div><FormLabel htmlFor="assistant-provider">Text provider</FormLabel>
                    <select id="assistant-provider" value={provider} disabled={!enabled || saving}
                        onChange={event => setProvider(event.target.value)} className="rounded border bg-background px-2 py-1">
                        {!stored.providers.length && <option value="">No eligible provider</option>}
                        {stored.providers.map(name => <option key={name} value={name}>{name}</option>)}
                    </select>
                </div>
                {!stored.providers.length && <p className="text-sm">Configure a tool-capable text provider to enable Ask AVA.</p>}
                <p className="text-sm text-muted-foreground">Apply your saved configuration to the AI Engine to use a newly selected provider.</p>
                <button type="submit" disabled={!dirty || saving} className="rounded border px-3 py-1 text-sm disabled:opacity-50">Save assistant settings</button>
            </form>}
    </ConfigCard>;
}
