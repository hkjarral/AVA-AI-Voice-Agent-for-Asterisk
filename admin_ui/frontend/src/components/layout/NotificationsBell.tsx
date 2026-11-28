import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { Bell, X } from 'lucide-react';
import { ControlledPopover } from '../ui/ControlledPopover';

export interface Notice {
    id: string;
    kind: 'agents_attention' | 'providers_attention' | 'update' | 'whats_new';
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
            ['agents_attention','providers_attention','update','whats_new'].includes(item.kind) &&
            typeof item.title === 'string' && typeof item.detail === 'string' &&
            typeof item.href === 'string' && item.href.startsWith('/') && !item.href.startsWith('//') &&
            ['info','warn'].includes(item.severity) && (item.created_at === null || typeof item.created_at === 'string') && typeof item.read === 'boolean')) {
        throw new Error('Invalid notifications response');
    }
    return data;
}
const forbidden = (reason: unknown) => (reason as {response?: {status?: number}} | null)?.response?.status === 403;

export function NotificationsBell() {
    const [open, setOpen] = useState(false);
    const [data, setData] = useState<Notices | null>(null);
    const [loadError, setLoadError] = useState(false);
    const [actionError, setActionError] = useState(false);
    const [pending, setPending] = useState<string | null>(null);
    const [noAccess, setNoAccess] = useState(false);
    const mounted = useRef(false);
    const request = useRef(0);
    const writing = useRef(false);
    const denied = useRef(false);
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
        if (next) {setActionError(false); void refresh();}
        setOpen(next);
    }} label="Notifications" title="Notifications: notices and updates that need your attention" trigger={<>
            <Bell className="h-4 w-4"/>
            {!loadError && !!data?.unread && <span aria-label={`${data.unread} unread notification${data.unread === 1 ? '' : 's'}`} title="Unread notifications" className="absolute -right-1 -top-1 min-w-4 rounded-full bg-foreground px-1 text-center text-[11px] font-medium leading-4 text-background tabular-nums">{data.unread}</span>}
        </>}>
            <div className="mb-4 flex items-center justify-between gap-2"><h2 className="text-sm font-semibold">Notifications</h2><button type="button" title="Close notifications" aria-label="Close notifications" className="rounded p-1 hover:bg-accent" onClick={() => setOpen(false)}><X size={16}/></button></div>
            {loadError && <div role="alert" className="mb-4 space-y-2 text-sm"><p>Could not load notifications. Last confirmed notices may be out of date.</p><button type="button" className="rounded border px-3 py-2 hover:bg-accent" onClick={() => void refresh()}>Retry</button></div>}
            {actionError && <p role="alert" className="mb-4 text-sm text-destructive">Could not update this notification. Try again.</p>}
            {noAccess && <p className="text-sm text-muted-foreground">You do not have access to notifications.</p>}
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
    </ControlledPopover>;
}
