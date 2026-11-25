import { Link } from 'react-router-dom';
import { Pill } from '../../components/ui';
import type { Alert } from './types';

export function AttentionBanner({ alert, canUndo = false }: { alert?: Alert | null; canUndo?: boolean }) {
    if (!alert) return null;
    return (
        <section
            aria-label="Needs attention"
            className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-2 rounded-xl sm:flex border border-warning bg-surface-1 px-4 py-3"
        >
            <div className="justify-self-start"><Pill tone={alert.severity === 'danger' ? 'danger' : 'info'}>Needs attention</Pill></div>
            <div className="col-span-2 row-start-2 min-w-0 break-words sm:flex-1">
                <strong>{alert.summary}</strong>
                <p className="text-sm text-muted-foreground">
                    {alert.subject} · {alert.detail}
                </p>
            </div>
            <Link className="col-start-2 row-start-1 text-sm font-semibold text-brand-text underline" to={alert.href}>
                {alert.kind === 'chat_change' ? (canUndo ? 'Review revision and Undo' : 'Review revision') : 'View details'}
            </Link>
        </section>
    );
}
