import axios from 'axios';
import { useEffect, useState } from 'react';
import { Button } from '../ui';
import CuratedReads from '../pbx/CuratedReads';
import ChatEngineBackups from './ChatEngineBackups';

type Switch = {enabled: boolean; version: number};
type Action = Switch & {
    name: string; title: string; risk: string; approve_capability: string;
    daily_ceiling: number | null; used_today: number; editable: boolean;
};
type Operations = {master: Switch; actions: Action[]};
const url = '/api/chat/actions';

function approvers(capability: string) {
    if (capability === 'config.approve') return 'Linked administrators with configuration approval';
    if (capability === 'outbound.call') return 'Linked administrators with outbound calling permission';
    return 'Linked administrators with ' + capability;
}

export default function ChatOperations() {
    const [data, setData] = useState<Operations | null>(null);
    const [error, setError] = useState('');
    const [revision, setRevision] = useState(0);
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        const controller = new AbortController();
        axios.get<Operations>(url, {signal: controller.signal}).then(({data}) => {
            if (!controller.signal.aborted) {
                setData(data);
                setError('');
            }
        }).catch(() => {
            if (!controller.signal.aborted) setError('Unable to read the chat action switches. Refresh Operations to try again.');
        });
        return () => controller.abort();
    }, [revision]);

    async function toggle(path: string, current: Switch) {
        if (busy) return;
        setBusy(true);
        try {
            const {data} = await axios.put<Operations>(url + path, {enabled: !current.enabled, expected: current.version});
            setData(data);
            setError('');
        } catch {
            setData(null);
            setError('The switch change could not be confirmed. Refresh Operations to check the current setting.');
        } finally {
            setBusy(false);
        }
    }

    return <section aria-labelledby="chat-operations-heading" className="space-y-4">
        <h2 id="chat-operations-heading" className="text-lg font-semibold">Chat operations</h2>
        <p>AVA can read supported Asterisk status and run the reviewed actions you enable. It cannot create extensions, ring groups or trunks.</p>
        <p>Create those in your PBX’s administration interface, or ask your PBX administrator to update the configuration files on plain Asterisk.</p>
        {!error && !data && <p role="status">Loading chat operations…</p>}
        {error && <p role="alert">{error}</p>}
        {data && <>
            <section className="space-y-2 rounded-lg border bg-card p-4">
                <h3 className="font-semibold">All chat actions · {data.master.enabled ? 'Available' : 'Suspended'}</h3>
                <p>Suspending chat actions stops every change from chat, including Undo. You can still undo eligible changes in web Change History.</p>
                <p>Someone who takes over the bot can impersonate a linked administrator and use the actions you enable. Check Home and Change History for changes.</p>
                <Button disabled={busy} variant="secondary" onClick={() => void toggle('/master', data.master)}>
                    {data.master.enabled ? 'Suspend chat actions' : 'Resume chat actions'}
                </Button>
            </section>
            {data.actions.map(action => <section key={action.name} className="space-y-2 rounded-lg border bg-card p-4">
                <h3 className="font-semibold">{action.title} · {action.enabled ? 'On' : 'Off'}{!data.master.enabled && ' · Suspended by master switch'}</h3>
                <p>{action.risk}</p>
                {action.name === 'proposal.apply' &&
                    <p>Turning off proposal approval or reaching the daily limit leaves an already issued Undo available while the master switch is on.</p>}
                {action.name === 'proposal.undo' &&
                    <p>The master switch controls Undo. Only the original approver can undo an eligible change from its result card within ten minutes.</p>}
                <dl className="text-sm"><dt className="font-medium">Who can approve</dt><dd>{approvers(action.approve_capability)}</dd></dl>
                <p className="text-sm">{action.daily_ceiling === null
                    ? action.used_today + ' used today (UTC) · No daily ceiling'
                    : action.used_today + ' of ' + action.daily_ceiling + ' used today (UTC)'}</p>
                {action.editable && <Button disabled={busy} variant="secondary"
                    onClick={() => void toggle('/settings/' + encodeURIComponent(action.name), action)}>
                    Turn {action.enabled ? 'off' : 'on'} {action.title}
                </Button>}
            </section>)}
        </>}
        <Button disabled={busy} variant="secondary" onClick={() => {setData(null); setRevision(v => v + 1);}}>
            Refresh operations
        </Button>
        {data && <CuratedReads canManage/>}
        <ChatEngineBackups/>
    </section>;
}
