import axios from 'axios';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, StatusBadge, Toggle } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { Modal } from '../ui/Modal';
import { focusRing } from '../ui/fieldControl';

type Switch = {enabled: boolean; version: number};
export type ChatAction = Switch & {
    name: string; title: string; risk: string; approve_capability: string;
    daily_ceiling: number | null; used_today: number; editable: boolean;
    /** Optional one-line description; the current API sends none, so rows show the first sentence of `risk`. */
    description?: string | null;
    /** proposal | service | engine | agent | call | pbx | pbx_member; absent on older Admin builds (name prefix is used). */
    family?: string | null;
};
type Operations = {master: Switch; actions: ChatAction[]};
const url = '/api/chat/actions';

/** Settings that belong to one action row: shown inline or in a side drawer. */
export type ActionTarget = {
    id: string;
    /** The API row that hosts these settings; a row is drawn for the target when no action matches. */
    anchor: (action: ChatAction) => boolean;
    title: string; line: string; tip: string;
    status?: string; badge?: ReactNode; drawer?: boolean;
    /** Draw the stand-in row only once the action switches have loaded (the same access gate). */
    requiresData?: boolean;
    render: () => ReactNode;
};

/** "config.approve" → "Needs: config approve". */
const needs = (capability: string) => 'Needs: ' + capability.replace(/[._]/g, ' ');
/** The visible one-liner when the API sends no description: the first sentence of the operator-facing risk. */
const firstSentence = (text: string) => text.match(/^.*?[.!?](?=\s|$)/)?.[0] ?? text;
const familyOf = (action: ChatAction) => action.family || action.name.split('.')[0];
const notes: Record<string, string> = {
    'proposal.apply': 'Turning this off or reaching the daily limit leaves an issued Undo available while All chat actions is on.',
    'proposal.undo': 'All chat actions controls Undo. Only the original approver can undo an eligible change from its result card within ten minutes.',
};
function usage(action: ChatAction) {
    return action.daily_ceiling === null ? action.used_today + ' used today (UTC)' : action.used_today + ' of ' + action.daily_ceiling + ' used today (UTC)';
}
/** Families in a fixed order (unknown ones after, in API order); API order within a family. */
const FAMILIES = ['proposal', 'service', 'engine', 'agent', 'call', 'pbx', 'pbx_member'];
function grouped(actions: ChatAction[]) {
    const order = [...FAMILIES];
    for (const action of actions) if (!order.includes(familyOf(action))) order.push(familyOf(action));
    return order.flatMap(family => actions.filter(action => familyOf(action) === family));
}

function Row({title, tip, line, status, control, configure, children}: {
    title: string; tip: ReactNode; line?: string; status?: ReactNode; control?: ReactNode; configure?: ReactNode; children?: ReactNode;
}) {
    return <div className="flex items-start gap-3 border-t border-border py-3 first:border-t-0" data-tool-row={title}>
        <div className="flex h-5 w-9 flex-none items-center">{control}</div>
        <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1 text-sm font-medium">{title}<HelpTooltip ariaLabel={'About ' + title} content={tip}/></div>
            {line && <p className="text-sm text-muted-foreground">{line}</p>}
            {status && <p className="text-xs text-muted-foreground tabular-nums">{status}</p>}
            {children}
        </div>
        {configure}
    </div>;
}

const configureClass = 'shrink-0 rounded-md px-2 py-1 text-sm font-medium text-brand-text hover:bg-surface-2 ' + focusRing;

export default function ChatOperations({targets = [], refreshKey = 0, drawer = null, onDrawer, guard, onChanged}: {
    targets?: ActionTarget[];
    /** Re-read the switches without clearing them, after a related setting changed elsewhere. */
    refreshKey?: number;
    drawer?: string | null;
    onDrawer?: (id: string | null) => void;
    /** Resolves false to keep an unsaved section open. */
    guard?: () => Promise<boolean>;
    onChanged?: (data: Operations) => void;
}) {
    const [data, setData] = useState<Operations | null>(null);
    const [error, setError] = useState('');
    const [revision, setRevision] = useState(0);
    const [busy, setBusy] = useState(false);
    // Inline settings start collapsed on every visit; one open at a time.
    const [open, setOpen] = useState<string | null>(null);
    const changed = useRef(onChanged);
    changed.current = onChanged;

    useEffect(() => {
        const controller = new AbortController();
        axios.get<Operations>(url, {signal: controller.signal}).then(({data}) => {
            if (controller.signal.aborted) return;
            if (!data?.master || !Array.isArray(data.actions)) throw new Error('Unavailable');
            setData(data);
            setError('');
        }).catch(() => {
            if (!controller.signal.aborted) setError('Unable to read the chat action switches. Select Refresh actions to try again.');
        });
        return () => controller.abort();
    }, [revision, refreshKey]);

    async function toggle(path: string, current: Switch) {
        if (busy) return;
        setBusy(true);
        try {
            const {data} = await axios.put<Operations>(url + path, {enabled: !current.enabled, expected: current.version});
            setData(data);
            setError('');
            changed.current?.(data);
        } catch {
            setData(null);
            setError('The switch change could not be confirmed. Select Refresh actions to check the current setting.');
        } finally {
            setBusy(false);
        }
    }
    async function expand(id: string) {
        if (open !== null && guard && !(await guard())) return;
        setOpen(open === id ? null : id);
    }

    const actions = data ? grouped(data.actions) : [];
    const hosts = new Map<string, ActionTarget>();
    for (const target of targets) {
        const host = actions.find(action => target.anchor(action) && !hosts.has(action.name));
        if (host) hosts.set(host.name, target);
    }
    const hosted = new Set(hosts.values());
    const switchFor = (action: ChatAction) => <Toggle aria-label={action.title} checked={action.enabled}
        disabled={busy || !action.editable} onChange={() => void toggle('/settings/' + encodeURIComponent(action.name), action)}/>;
    const statusFor = (action: ChatAction, extra?: string) => [action.enabled ? 'On' : 'Off',
        ...(data && !data.master.enabled ? ['Suspended by All chat actions'] : []), usage(action), ...(extra ? [extra] : [])].join(' · ');
    const configureButton = (target: ActionTarget) => target.drawer
        ? <button type="button" className={configureClass} aria-haspopup="dialog" aria-label={'Configure ' + target.title} onClick={() => onDrawer?.(target.id)}>Configure ›</button>
        : <button type="button" className={configureClass} aria-expanded={open === target.id} aria-controls={'tool-settings-' + target.id}
            aria-label={(open === target.id ? 'Hide ' : 'Configure ') + target.title} onClick={() => void expand(target.id)}>{open === target.id ? 'Hide' : 'Configure'}</button>;
    const inline = (target?: ActionTarget) => target && !target.drawer && open === target.id
        ? <div id={'tool-settings-' + target.id} className="mt-3 min-w-0">{target.render()}</div> : null;
    const row = (target: ActionTarget) => <Row key={target.id} title={target.title} tip={target.tip} line={target.line}
        status={<>{target.status}{target.badge && <span className={(target.status ? 'ml-2 ' : '') + 'inline-flex align-middle'}>{target.badge}</span>}</>}
        configure={configureButton(target)}>{inline(target)}</Row>;
    const active = targets.find(target => target.drawer && target.id === drawer);
    const activeHost = active && actions.find(action => hosts.get(action.name) === active);

    return <section aria-labelledby="chat-operations-heading" className="space-y-3 rounded-lg border bg-card p-4">
        <h2 id="chat-operations-heading" className="text-base font-semibold">What AVA may do from chat</h2>
        <div className="flex items-center gap-1 text-sm text-muted-foreground">AVA reads call history, live calls and trunk status through this server. Each switch below allows a change; every change still needs your approval in chat. Who may ask is set per person under People.
            <HelpTooltip ariaLabel="About chat actions" content="AVA cannot create extensions, ring groups or trunks. Create those in your PBX’s administration interface, or ask your PBX administrator to update the configuration files on plain Asterisk."/></div>
        {!error && !data && <p role="status">Loading chat actions…</p>}
        {error && <p role="alert">{error}</p>}
        <div>
            {data && <>
                <Row title="All chat actions" status={data.master.enabled ? 'Available' : 'Suspended'}
                    tip="Off suspends every action below at once, including Undo. You can still undo eligible changes in web Change History. Someone who takes over the bot can impersonate a linked administrator and use the actions you enable, so check Home and Change History for changes."
                    control={<Toggle aria-label="All chat actions" checked={data.master.enabled} disabled={busy} onChange={() => void toggle('/master', data.master)}/>}/>
                {actions.map(action => {
                    const target = hosts.get(action.name);
                    const tip = <><span className="block">{[action.risk, notes[action.name]].filter(Boolean).join(' ')}</span>
                        <span className="mt-1 block text-muted-foreground">{needs(action.approve_capability)}</span></>;
                    return <Row key={action.name} title={action.title} tip={tip} line={action.description || firstSentence(action.risk)}
                        status={<>{statusFor(action, target?.status)}{target?.badge && <span className="ml-2 inline-flex align-middle">{target.badge}</span>}</>}
                        control={switchFor(action)} configure={target && configureButton(target)}>{inline(target)}</Row>;
                })}
            </>}
            {/* Stand-in rows wait for the switches so a row never jumps once they load. */}
            {targets.filter(target => !hosted.has(target) && (data || (error && !target.requiresData))).map(row)}
        </div>
        <Button size="sm" disabled={busy} variant="secondary" onClick={() => {setData(null); setRevision(v => v + 1);}}>Refresh actions</Button>
        <Modal drawer isOpen={!!active} title={active?.title ?? ''} size="lg" onClose={() => onDrawer?.(null)}
            headerActions={active && <>
                {activeHost && <>{switchFor(activeHost)}<StatusBadge>{activeHost.enabled ? 'On' : 'Off'}</StatusBadge></>}
                {active.badge ?? (!activeHost && active.status && <StatusBadge>{active.status}</StatusBadge>)}
            </>}
            footer={<Button variant="secondary" onClick={() => onDrawer?.(null)}>Close</Button>}>
            {active?.render()}
        </Modal>
    </section>;
}
