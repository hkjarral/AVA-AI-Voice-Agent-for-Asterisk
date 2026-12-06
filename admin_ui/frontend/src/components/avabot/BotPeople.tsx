import { useEffect, useRef, useState } from 'react';
import { languageName } from '../../utils/languages';
import axios from 'axios';
import MyChatPanel from '../account/MyChatPanel';
import { Button } from '../ui';

type Account = {
    id: string;
    username: string;
    disabled: boolean;
    role: string;
    capabilities: string[];
};
type ChatLink = {
    id: string;
    account_id: string;
    channel: string;
    external_id: string;
    last_used_at: number | null;
    /** Reply language in effect for this link; absent on servers without per-person languages. */
    effective_language?: string | null;
    /** Actions this chat can propose now (account grants and Tools switches); absent on older servers. */
    chat_actions?: string[];
};
type PersonLink = ChatLink & { account?: Account };

function actions(account?: Account) {
    if (!account || account.disabled) return 'Access disabled';
    const grants: string[] = [];
    if (account.capabilities.includes('calls.read')) grants.push('Read call counts');
    if (account.capabilities.includes('calls.content')) grants.push('Read call content');
    if (account.capabilities.includes('config.read')) grants.push('Read configuration');
    if (account.role === 'admin' && account.capabilities.includes('config.approve'))
        grants.push('Approve changes');
    if (account.capabilities.includes('outbound.call')) grants.push('Place calls from chat');
    return grants.join(' · ') || 'No chat permissions';
}

export default function BotPeople({ named }: { named: boolean }) {
    const [rows, setRows] = useState<PersonLink[] | null>(null);
    const [refresh, setRefresh] = useState(0);
    const [error, setError] = useState('');
    const [selected, setSelected] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const mutation = useRef<AbortController | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        setError('');
        setRows(null);
        Promise.all([
            axios.get<ChatLink[]>('/api/chat/links', { signal: controller.signal }),
            axios.get<{ users: Account[] }>('/api/users', { signal: controller.signal }),
        ])
            .then(([links, directory]) => {
                if (controller.signal.aborted) return;
                const byId = new Map(directory.data.users.map(user => [user.id, user]));
                setRows(links.data.map(row => ({ ...row, account: byId.get(row.account_id) })));
            })
            .catch(() => {
                if (!controller.signal.aborted) setError('Could not load linked accounts. Check your Admin connection and select Refresh.');
            });
        return () => controller.abort();
    }, [refresh]);
    useEffect(() => () => mutation.current?.abort(), []);

    async function unlink(id: string) {
        if (mutation.current) return;
        const controller = new AbortController();
        mutation.current = controller;
        setBusy(true);
        setError('');
        try {
            await axios.delete('/api/chat/links/' + encodeURIComponent(id), {
                signal: controller.signal,
            });
            if (!controller.signal.aborted) {
                setSelected(null);
                setRefresh(n => n + 1);
            }
        } catch {
            if (!controller.signal.aborted) setError('AVA could not confirm the unlink. Select Refresh and check whether the link is still listed before retrying.');
        } finally {
            if (!controller.signal.aborted) setBusy(false);
            mutation.current = null;
        }
    }
    return (
        <section aria-label="People" className="space-y-4 py-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-lg font-semibold">Linked accounts</h2>
                <a href="/users" className="text-brand-text underline">
                    Edit permissions in Users
                </a>
            </div>
            {error && (
                <div role="alert">
                    {error}{' '}
                    <Button variant="ghost" onClick={() => setRefresh(n => n + 1)}>
                        Refresh
                    </Button>
                </div>
            )}
            {!error && rows === null && <p>Loading linked accounts…</p>}
            {rows?.length === 0 && <p>No linked accounts.</p>}
            <ul className="divide-y">
                {rows?.map(row => (
                    <li key={row.id} className="space-y-1 py-3">
                        <p className="font-medium">
                            {row.account?.username ?? 'Unavailable account'}
                        </p>
                        <p>
                            {row.channel} · {row.external_id}{row.effective_language ? ' · replies in ' + languageName(row.effective_language) : ''}
                        </p>
                        <p className="text-sm">{actions(row.account)}</p>
                        {row.chat_actions && (
                            <p className="text-sm">
                                {row.chat_actions.length
                                    ? 'Chat actions: ' + row.chat_actions.join(' · ')
                                    : 'Chat actions: none this person can propose now (check Tools > AVA Bot > Actions)'}
                            </p>
                        )}
                        <p className="text-sm text-muted-foreground">
                            Last used{' '}
                            {row.last_used_at
                                ? new Date(row.last_used_at * 1000).toLocaleString()
                                : '—'}
                        </p>
                        {row.id === selected ? (
                            <div className="flex gap-2">
                                <Button
                                    variant="danger"
                                    disabled={busy}
                                    onClick={() => void unlink(row.id)}
                                >
                                    Confirm unlink
                                </Button>
                                <Button
                                    variant="secondary"
                                    disabled={busy}
                                    onClick={() => setSelected(null)}
                                >
                                    Cancel
                                </Button>
                            </div>
                        ) : (
                            <Button
                                variant="secondary"
                                disabled={busy}
                                aria-label={'Unlink ' + row.external_id}
                                onClick={() => setSelected(row.id)}
                            >
                                Unlink
                            </Button>
                        )}
                    </li>
                ))}
            </ul>
            {named && <MyChatPanel named />}
        </section>
    );
}
