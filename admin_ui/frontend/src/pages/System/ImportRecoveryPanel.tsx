import {useRef, useState} from 'react';
import axios from 'axios';

export type ImportIncident = {group_id: string; files: Record<string, string>};

export default function ImportRecoveryPanel({incident, onAccepted, onRetry}: {
    incident: ImportIncident; onAccepted: (revision: number) => void; onRetry: () => void;
}) {
    const [confirm, setConfirm] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const sending = useRef(false);
    async function accept() {
        if (sending.current) return;
        sending.current = true;
        setBusy(true);
        setError('');
        try {
            const {data} = await axios.post(`/api/changes/import-recovery/${incident.group_id}/accept`,
                {decision: 'accept_current_files'});
            if (!Number.isSafeInteger(data?.rev) || data.rev < 1) throw new Error();
            onAccepted(data.rev);
        } catch {
            setError('Acceptance could not be confirmed. Refresh recovery status before trying again.');
        } finally {
            sending.current = false;
            setBusy(false);
        }
    }
    const button = 'rounded-md border border-border px-3 py-2 text-sm font-medium focus-visible:ring-2 focus-visible:ring-primary';
    return <section aria-label="Backup import recovery" className="space-y-3 rounded-lg border border-destructive/40 bg-card p-4">
        <h2 className="font-semibold">Backup import needs recovery</h2>
        <p>Configuration saves are blocked because the restore could not finish. Check each file before accepting its current state.</p>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 text-sm">{Object.entries(incident.files).map(([name, state]) =>
            <div key={name} className="contents"><dt>{name === 'yaml' ? 'Local YAML' : 'Environment file'}</dt><dd>{state}</dd></div>)}</dl>
        {confirm ? <>
            <p>Accepting ends automatic restore attempts for this import and records the current file states in Change History. Missing files will stay missing.</p>
            <div className="flex flex-wrap gap-2"><button type="button" disabled={busy} className={button} onClick={() => setConfirm(false)}>Cancel</button>
                <button type="button" disabled={busy} className={button} onClick={() => void accept()}>Confirm acceptance</button></div>
        </> : <button type="button" className={button} onClick={() => setConfirm(true)}>Accept the current files as they are</button>}
        <button type="button" disabled={busy} className="block text-sm text-primary underline" onClick={onRetry}>Refresh recovery status</button>
        {error && <p role="alert">{error}</p>}
    </section>;
}
