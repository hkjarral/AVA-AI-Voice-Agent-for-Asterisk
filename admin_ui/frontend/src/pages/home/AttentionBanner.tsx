import { Link } from 'react-router-dom';
import { Pill } from '../../components/ui';
import type { Alert } from './types';

export function AttentionBanner({ alert }: { alert?: Alert | null }) {
    if (!alert) return null;
    return (
        <section
            aria-label="Needs attention"
            className="flex flex-wrap items-center gap-3 rounded-xl border border-warning bg-surface-1 px-4 py-3"
        >
            <Pill tone={alert.severity === 'danger' ? 'danger' : 'info'}>Needs attention</Pill>
            <div className="min-w-0 flex-1">
                <strong>{alert.summary}</strong>
                <p className="text-sm text-muted-foreground">
                    {alert.subject} · {alert.detail}
                </p>
            </div>
            <Link className="text-sm font-semibold text-brand-text underline" to={alert.href}>
                View details
            </Link>
        </section>
    );
}
