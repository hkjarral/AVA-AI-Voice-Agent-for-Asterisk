import {useSyncExternalStore} from 'react';
import {X} from 'lucide-react';
import {toast} from 'sonner';

export type NotifyKind = 'success' | 'error' | 'info';
export type NotifyOptions = {
    href?: string; hrefLabel?: string; record?: boolean;
    /** Client-side navigation for the link; defaults to the app router registered by the shell. */
    navigate?: (to: string) => void;
};
export type ActivityEntry = {id: string; at: number; kind: NotifyKind; message: string; href?: string; hrefLabel?: string};
export type ActivitySnapshot = {entries: readonly ActivityEntry[]; unseen: number};

// Session-only "Recent activity" for the bell: in memory, cleared on reload.
const LIMIT = 20;
let snapshot: ActivitySnapshot = {entries: [], unseen: 0};
let sequence = 0;
const listeners = new Set<() => void>();
let routerNavigate: ((to: string) => void) | null = null;

function publish(next: ActivitySnapshot) {
    snapshot = next;
    listeners.forEach(listener => listener());
}
export function subscribeActivity(listener: () => void) {
    listeners.add(listener);
    return () => {listeners.delete(listener);};
}
export const getActivity = () => snapshot;
export function markActivitySeen() {
    if (snapshot.unseen) publish({...snapshot, unseen: 0});
}
export function clearActivity() {
    publish({entries: [], unseen: 0});
}
export const useActivity = () => useSyncExternalStore(subscribeActivity, getActivity, getActivity);
/** Registered by the app shell so toast links navigate inside the single-page app. */
export function setNotifyNavigator(navigate: ((to: string) => void) | null) {
    routerNavigate = navigate;
}

export function notify(kind: NotifyKind, message: string, opts: NotifyOptions = {}) {
    const {href, hrefLabel, record = kind === 'error', navigate} = opts;
    if (record) {
        const entry: ActivityEntry = {id: `activity-${++sequence}`, at: Date.now(), kind, message, ...(href ? {href, hrefLabel} : {})};
        publish({entries: [entry, ...snapshot.entries].slice(0, LIMIT), unseen: Math.min(LIMIT, snapshot.unseen + 1)});
    }
    const error = kind === 'error';
    return toast.custom(id => <div role={error ? 'alert' : 'status'} aria-live={error ? 'assertive' : 'polite'}
        className={`flex w-full items-start gap-4 rounded-lg border bg-card p-4 text-sm text-card-foreground shadow-lg ${error ? 'border-danger' : 'border-border'}`}>
        <div className="min-w-0 break-words">
            <span className={error ? 'text-danger' : undefined}>{message}</span>
            {href && <> <a className="text-brand-text underline" href={href} onClick={event => {
                const go = navigate ?? routerNavigate;
                if (!go || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                toast.dismiss(id);
                go(href);
            }}>{hrefLabel ?? 'Open'}</a></>}
        </div>
        <button type="button" aria-label="Close notification" title="Close notification" onClick={() => toast.dismiss(id)}
            className="ml-auto shrink-0 rounded p-1 hover:bg-accent"><X size={16}/></button>
    </div>, {duration: error ? Infinity : 6000, position: 'bottom-right'});
}
