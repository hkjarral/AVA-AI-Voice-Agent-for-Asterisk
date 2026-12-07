import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button, Toggle } from '../ui';

type Action = {
    id: number;
    at: string;
    actor: string | null;
    channel: string;
    kind: string;
    result: string;
    revision: number | null;
    call_id: string | null;
    record_id: string | null;
    message_text: string | null;
};
type Page = { actions: Action[]; next_before: number | null };

export default function AssistantActivity() {
    const [cursor, setCursor] = useState<number | null>(null);
    const [previous, setPrevious] = useState<(number | null)[]>([]);
    const [page, setPage] = useState<Page | null>(null);
    const [capture, setCapture] = useState<boolean | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [refresh, setRefresh] = useState(0);
    useEffect(() => {
        let current = true;
        setPage(null);
        setCapture(null);
        setError('');
        const url = '/api/chat/activity?limit=25' + (cursor === null ? '' : '&before=' + cursor);
        Promise.all([
            axios.get<Page>(url),
            axios.get<{ capture_text: boolean }>('/api/chat/activity/settings'),
        ])
            .then(([actions, settings]) => {
                if (current) {
                    setPage(actions.data);
                    setCapture(settings.data.capture_text);
                }
            })
            .catch(() => {
                if (current) setError('AVA could not load assistant activity. Check your Admin connection and select Refresh activity.');
            });
        return () => {
            current = false;
        };
    }, [cursor, refresh]);
    async function updateCapture() {
        if (capture === null || busy) return;
        setBusy(true);
        setError('');
        try {
            const { data } = await axios.put<{ capture_text: boolean }>(
                '/api/chat/activity/settings',
                { capture_text: !capture, expected: capture }
            );
            setCapture(data.capture_text);
            if (!data.capture_text)
                setPage(
                    p => p && { ...p, actions: p.actions.map(a => ({ ...a, message_text: null })) }
                );
        } catch {
            setError('Could not save the capture setting. Refresh activity before retrying.');
        } finally {
            setBusy(false);
        }
    }
    return (
        <section
            aria-label="Assistant activity"
            className="space-y-4 rounded-lg border bg-card p-4"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-lg font-semibold">Assistant activity</h2>
                <Button variant="secondary" disabled={busy} onClick={() => setRefresh(n => n + 1)}>
                    Refresh activity
                </Button>
            </div>
            {error && <p role="alert">{error}</p>}
            {capture !== null && (
                <div className="space-y-1">
                    <div className="flex items-center gap-1"><label className="flex items-center gap-2">
                        <Toggle
                            role="checkbox"
                            checked={capture}
                            disabled={busy}
                            onChange={updateCapture}
                        />
                        Capture message text for troubleshooting
                    </label><HelpTooltip content="Include linked chat message text, except agent requests and private call details. Activity still records their status and timing."/></div>
                    <p className="text-sm text-muted-foreground">
                        Capture includes linked chat messages except agent requests and private call details. Activity still records their status and timing.
                        Turning it off clears previously captured text.
                    </p>
                </div>
            )}
            {!page && !error && <p role="status">Loading activity…</p>}
            {page?.actions.length === 0 && <p>No chat activity recorded yet.</p>}
            {Boolean(page?.actions.length) && (
                <ul className="divide-y">
                    {page!.actions.map(action => (
                        <li key={action.id} className="space-y-1 py-3">
                            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                                <strong>{action.actor ?? 'Unlinked or removed account'}</strong>
                                <span>{action.channel}</span>
                                <span>
                                    {action.kind} · {action.result.replace(/_/g, ' ')}
                                </span>
                                <time
                                    className="text-sm text-muted-foreground"
                                    dateTime={action.at}
                                >
                                    {new Date(action.at).toLocaleString()}
                                </time>
                            </div>
                            {action.message_text && capture && (
                                <p className="whitespace-pre-wrap break-words">
                                    {action.message_text}
                                </p>
                            )}
                            <div className="flex gap-3">
                                {action.revision !== null && (
                                    <Link to={'/changes?rev=' + action.revision}>
                                        Revision {action.revision}
                                    </Link>
                                )}
                                {action.record_id ? (
                                    <Link
                                        to={'/history?id=' + encodeURIComponent(action.record_id)}
                                    >
                                        View call
                                    </Link>
                                ) : (
                                    action.call_id && <span>Call record unavailable</span>
                                )}
                            </div>
                        </li>
                    ))}
                </ul>
            )}
            {(previous.length > 0 || page?.next_before) && (
                <div className="flex gap-2">
                    {previous.length > 0 && (
                        <Button
                            variant="secondary"
                            disabled={busy || !page}
                            onClick={() => {
                                setCursor(previous[previous.length - 1]);
                                setPrevious(p => p.slice(0, -1));
                            }}
                        >
                            Newer activity
                        </Button>
                    )}
                    {page?.next_before && (
                        <Button
                            variant="secondary"
                            disabled={busy}
                            onClick={() => {
                                setPrevious(p => [...p, cursor]);
                                setCursor(page.next_before);
                            }}
                        >
                            Older activity
                        </Button>
                    )}
                </div>
            )}
        </section>
    );
}
