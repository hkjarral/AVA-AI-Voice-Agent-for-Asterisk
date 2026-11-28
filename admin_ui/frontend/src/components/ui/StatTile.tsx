import type { ReactNode } from 'react';
import { Sparkline } from './Sparkline';
export function StatTile({ label, value, hint, trend }: {
    label: ReactNode; value: ReactNode; hint?: ReactNode; trend?: number[];
}) {
    return <div className="min-w-0 rounded-xl border bg-surface-1 px-4 py-3">
        <dl><dt className="text-sm text-muted-foreground">{label}</dt>
            <dd className="text-2xl font-semibold tracking-tight tabular-nums">{value}</dd></dl>
        {hint && <p className="text-xs text-muted-foreground tabular-nums">{hint}</p>}
        {trend && <Sparkline values={trend} />}
    </div>;
}
