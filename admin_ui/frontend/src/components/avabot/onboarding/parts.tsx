import { LoaderCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { Button } from '../../ui';
import { focusRing } from '../../ui/fieldControl';

/** One plain status line; errors always carry a recovery action. */
export function Line({tone, children, action}: {tone: 'ok' | 'wait' | 'err' | 'quiet'; children: ReactNode; action?: ReactNode}) {
    const colour = tone === 'ok' ? 'text-success' : tone === 'err' ? 'text-danger' : 'text-muted-foreground';
    return <div role={tone === 'err' ? 'alert' : 'status'} className={'mt-3 flex flex-wrap items-center gap-2 text-sm ' + colour}>
        {tone === 'wait' && <LoaderCircle aria-hidden="true" className="h-4 w-4 motion-safe:animate-spin"/>}
        {tone === 'ok' && <span aria-hidden="true">✓</span>}
        <span>{children}</span>{action}
    </div>;
}

/** Selectable card; a plain button so it needs no form label. */
export function Choice({selected, disabled, title, children, note, onSelect}: {
    selected: boolean; disabled?: boolean; title: string; children?: ReactNode; note?: ReactNode; onSelect: () => void;
}) {
    return <button type="button" aria-pressed={selected} disabled={disabled} onClick={onSelect}
        className={'flex min-h-20 flex-col items-start gap-1 rounded-lg border p-3 text-left disabled:cursor-not-allowed disabled:opacity-55 ' + focusRing + ' ' +
            (selected ? 'border-brand-text bg-brand-muted' : 'border-border bg-surface-1 hover:bg-surface-2')}>
        <span className="text-sm font-semibold">{title}</span>
        {children && <span className="text-xs text-muted-foreground">{children}</span>}
        {note && <span className="text-xs font-medium text-brand-text">{note}</span>}
    </button>;
}

export function Foot({onBack, children, status}: {onBack?: () => void; children?: ReactNode; status?: ReactNode}) {
    return <div className="mt-6 flex flex-wrap items-center justify-between gap-3 border-t pt-4">
        {onBack ? <Button variant="ghost" onClick={onBack}>Back</Button> : <span className="text-xs text-muted-foreground">{status}</span>}
        <div className="flex flex-wrap items-center gap-2">{onBack && status && <span className="text-xs text-muted-foreground">{status}</span>}{children}</div>
    </div>;
}

export function StepTitle({title, lead}: {title: string; lead: ReactNode}) {
    return <><h2 className="text-lg font-semibold">{title}</h2><p className="mt-1 text-sm text-muted-foreground">{lead}</p></>;
}

/** An in-page link that opens the AVA Bot Profile tab; the setup flow keeps its step. */
export function ProfileLink({onOpen, children}: {onOpen: () => void; children: ReactNode}) {
    return <a href="/ava-bot#profile" className={'text-brand-text underline underline-offset-2 ' + focusRing}
        onClick={event => { event.preventDefault(); onOpen(); }}>{children}</a>;
}

export const externalLink = 'inline-flex items-center justify-center gap-2 rounded-lg border border-border bg-surface-1 px-3 py-2 text-sm font-medium hover:bg-surface-2 ' + focusRing;
