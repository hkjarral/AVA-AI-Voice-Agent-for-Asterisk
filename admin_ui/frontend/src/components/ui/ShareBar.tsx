import type { ReactNode } from 'react';

/** Accent progress/share bar on the muted track, with an optional label-left / value-right row. */
export function ShareBar({ value, max = 100, label, valueLabel, ariaLabel }: {
    value: number; max?: number; label?: ReactNode; valueLabel?: ReactNode; ariaLabel?: string;
}) {
    const share = max > 0 && Number.isFinite(value) ? Math.min(100, Math.max(0, (value / max) * 100)) : 0;
    const row = label !== undefined || valueLabel !== undefined;
    return <div className="min-w-0">
        {row && <div className="flex items-baseline justify-between gap-2 text-xs">
            <span className="min-w-0 truncate">{label}</span>
            <span className="shrink-0 tabular-nums text-muted-foreground">{valueLabel}</span>
        </div>}
        <div className={`${row ? 'mt-1 ' : ''}h-1.5 overflow-hidden rounded-full bg-muted`}
            {...(ariaLabel ? { role: 'img', 'aria-label': ariaLabel } : { 'aria-hidden': true })}>
            <div data-share-fill className="h-full rounded-full bg-brand-text" style={{ width: `${Math.round(share * 10) / 10}%` }} />
        </div>
    </div>;
}
