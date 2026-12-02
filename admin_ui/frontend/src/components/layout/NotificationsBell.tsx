import { useCallback, useEffect, useId, useRef, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { Bell, X } from 'lucide-react';
import { ControlledPopover } from '../ui/ControlledPopover';
import { markActivitySeen, useActivity } from '../ui/notify';
import { formatAgo } from '../../utils/formatDate';

export interface Notice {
    id: string;
    kind: 'agents_attention' | 'providers_attention' | 'update' | 'whats_new' | 'bot_lifecycle';
    title: string;
    detail: string;
    href: string;
    severity: 'info' | 'warn';
    created_at: string | null;
    read: boolean;
}
interface Notices { items: Notice[]; unread: number }
function noticesPayload(value: unknown): Notices {
    const data = value as Notices;
    if (!data || !Number.isInteger(data.unread) || data.unread < 0 || !Array.isArray(data.items) ||
        !data.items.every(item => item && typeof item.id === 'string' &&
            ['agents_attention','providers_attention','update','whats_new','bot_lifecycle'].includes(item.kind) &&
            typeof item.title === 'string' && typeof item.detail === 'string' &&
            typeof item.href === 'string' && item.href.startsWith('/') && !item.href.startsWith('//') &&
            ['info','warn'].includes(item.severity) && (item.created_at === null || typeof item.created_at === 'string') && typeof item.read === 'boolean')) {
        throw new Error('Invalid notifications response');
    }
    return data;
}
const forbidden = (reason: unknown) => (reason as {response?: {status?: number}} | null)?.response?.status === 403;

/** Server notices need config.read; the session's Recent activity is shown to every signed-in user. */
export function NotificationsBell({serverNotices = true}: {serverNotices?: boolean} = {}) {
    const [open, setOpen] = useState(false);
    const [data, setData] = useState<Notices | null>(null);
    const [loadError, setLoadError] = useState(false);
    const [actionError, setActionError] = useState(false);
    const [pending, setPending] = useState<string | null>(null);
    const [noAccess, setNoAccess] = useState(!serverNotices);
    const activity = useActivity();
    const activityHeading = useId();
    const mounted = useRef(false);
    const request = useRef(0);
    const writing = useRef(false);
    const denied = useRef(!serverNotices);
    const refresh = useCallback(async () => {
        if (writing.current || denied.current) return;
        const current = ++request.current;
        try {
            const response = await axios.get<Notices>('/api/notices');
            const next = noticesPayload(response.data);
            if (mounted.current && request.current === current) {setData(next); setLoadError(false);}
        } catch (reason) {
            if (mounted.current && request.current === current) {
                if (forbidden(reason)) {denied.current = true; setNoAccess(true); setData(null); setLoadError(false);}
                else setLoadError(true);
            }
        }
    }, []);
    useEffect(() => {
        mounted.current = true;
        void refresh();
        const timer = window.setInterval(() => void refresh(), 60000);
        return () => {mounted.current = false; window.clearInterval(timer);};
    }, [refresh]);
    useEffect(() => {if (open && activity.unseen) markActivitySeen();}, [open, activity.unseen]);
    const unread = (!loadError && data?.unread ? data.unread : 0) + activity.unseen;
    async function update(item: Notice, action: 'read' | 'dismiss') {
        if (writing.current || denied.current || (action === 'dismiss' && item.kind !== 'whats_new')) return;
        writing.current = true;
        ++request.current;
        setPending(item.id); setActionError(false);
        try {
            const response = await axios.post<Notices>(`/api/notices/${encodeURIComponent(item.id)}/${action}`);
            const next = noticesPayload(response.data);
            if (!mounted.current) return;
            ++request.current;
            setData(next); setLoadError(false);
        } catch (reason) {
            if (mounted.current) {
                if (forbidden(reason)) {denied.current = true; setNoAccess(true); setData(null); setLoadError(false);}
                else setActionError(true);
            }
        } finally {
            writing.current = false;
            if (mounted.current) setPending(null);
        }
    }
    return <ControlledPopover open={open} onOpenChange={next => {
        if (next) {setActionError(false); markActivitySeen(); void refresh();}
        setOpen(next);
    }} label="Notifications" title="Notifications: notices and updates that need your attention" trigger={<>
            <Bell className="h-4 w-4"/>
            {!!unread && <span aria-label={`${unread} unread notification${unread === 1 ? '' : 's'}`} title="Unread notifications" className="absolute -right-1 -top-1 min-w-4 rounded-full bg-foreground px-1 text-center text-[11px] font-medium leading-4 text-background tabular-nums">{unread}</span>}
        </>}>
            <div className="mb-4 flex items-center justify-between gap-2"><h2 className="text-sm font-semibold">Notifications</h2><button type="button" title="Close notifications" aria-label="Close notifications" className="rounded p-1 hover:bg-accent" onClick={() => setOpen(false)}><X size={16}/></button></div>
            {loadError && <div role="alert" className="mb-4 space-y-2 text-sm"><p>Could not load notifications. Last confirmed notices may be out of date.</p><button type="button" className="rounded border px-3 py-2 hover:bg-accent" onClick={() => void refresh()}>Retry</button></div>}
            {actionError && <p role="alert" className="mb-4 text-sm text-destructive">Could not update this notification. Try again.</p>}
            {!data && !loadError && !noAccess && <p role="status" className="text-sm text-muted-foreground">Loading notifications…</p>}
            {data && !data.items.length && !loadError && <p className="text-sm text-muted-foreground">Nothing needs your attention</p>}
            {!!data?.items.length && <ul className="space-y-4">{data.items.map(item => <li key={item.id} className="space-y-2 border-t border-border pt-4 first:border-0 first:pt-0">
                <Link to={item.href} onClick={() => setOpen(false)} className={`text-sm hover:underline ${item.read ? 'font-medium' : 'font-semibold'}`}>{item.title}</Link>
                <p title={item.detail} className="truncate text-sm text-muted-foreground">{item.detail}</p>
                <div className="flex gap-2 text-xs">
                    {!item.read && <button type="button" disabled={pending !== null} className="rounded border px-2 py-1 hover:bg-accent disabled:opacity-50" onClick={() => void update(item, 'read')}>Mark read</button>}
                    {item.kind === 'whats_new' && <button type="button" disabled={pending !== null} className="rounded border px-2 py-1 hover:bg-accent disabled:opacity-50" onClick={() => void update(item, 'dismiss')}>Dismiss</button>}
                </div>
            </li>)}</ul>}
            <section aria-labelledby={activityHeading} className={noAccess ? undefined : 'mt-4 border-t border-border pt-4'}>
                <h3 id={activityHeading} className="mb-2 text-xs font-semibold text-muted-foreground">Recent activity</h3>
                {!activity.entries.length ? <p className="text-sm text-muted-foreground">No recent activity</p> :
                    <ul className="max-h-64 space-y-3 overflow-y-auto">{activity.entries.map(entry => <li key={entry.id} className="space-y-1 text-sm">
                        <p className={entry.kind === 'error' ? 'break-words text-danger' : 'break-words'}>{entry.message}</p>
                        <p className="text-xs text-muted-foreground">{formatAgo(entry.at)}{entry.href && <> · <Link to={entry.href} onClick={() => setOpen(false)} className="text-brand-text hover:underline">{entry.hrefLabel ?? 'Open'}</Link></>}</p>
                    </li>)}</ul>}
            </section>
    </ControlledPopover>;
}
