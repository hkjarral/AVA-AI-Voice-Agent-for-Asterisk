import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { focusRing } from './fieldControl';

export type BadgeTone = 'completed' | 'transferred' | 'failed' | 'abandoned' | 'neutral';
const tones: Record<BadgeTone, string> = {
    completed: 'border-success/25 bg-success-muted text-success',
    transferred: 'border-info/25 bg-info-muted text-info',
    failed: 'border-danger/25 bg-danger-muted text-danger',
    abandoned: 'border-brand-text/25 bg-brand-muted text-brand-text',
    neutral: 'border-border bg-surface-2 text-muted-foreground',
};
const base = 'inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-0.5 text-xs font-medium tabular-nums';

/** Tinted status pill; becomes a link (`to`) or a button (`onClick`) when it filters a list. */
export function StatusBadge({ tone = 'neutral', children, to, onClick, ariaLabel }: {
    tone?: BadgeTone; children: ReactNode; to?: string; onClick?: () => void; ariaLabel?: string;
}) {
    const className = `${base} ${tones[tone]}`;
    const interactive = `${className} hover:brightness-110 ${focusRing}`;
    if (to) return <Link to={to} aria-label={ariaLabel} className={interactive}>{children}</Link>;
    if (onClick) return <button type="button" aria-label={ariaLabel} onClick={onClick} className={interactive}>{children}</button>;
    return <span aria-label={ariaLabel} className={className}>{children}</span>;
}

export const OUTCOMES = {
    completed: { label: 'Completed', tone: 'completed' },
    transferred: { label: 'Transferred', tone: 'transferred' },
    abandoned: { label: 'Abandoned', tone: 'abandoned' },
    no_response: { label: 'No response', tone: 'neutral' },
    failed: { label: 'Failed', tone: 'failed' },
    unknown: { label: 'Unknown', tone: 'neutral' },
} as const satisfies Record<string, { label: string; tone: BadgeTone }>;
export type OutcomeKey = keyof typeof OUTCOMES;
export const outcomeBadge = (outcome: string) => OUTCOMES[outcome as OutcomeKey] ?? OUTCOMES.unknown;

/** Recorded call outcome (dashboard projection keys); unrecognised values show as Unknown. */
export function OutcomeBadge({ outcome, count, to, onClick }: { outcome: string; count?: number; to?: string; onClick?: () => void }) {
    const badge = outcomeBadge(outcome);
    return <StatusBadge tone={badge.tone} to={to} onClick={onClick}>{count === undefined ? badge.label : `${count.toLocaleString()} ${badge.label}`}</StatusBadge>;
}
