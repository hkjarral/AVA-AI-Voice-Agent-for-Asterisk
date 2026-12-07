import type { ReactNode } from 'react';
const tones = {
    success: 'bg-success-muted text-success',
    danger: 'bg-danger-muted text-danger',
    info: 'bg-info-muted text-info',
    neutral: 'bg-surface-2 text-muted-foreground',
    brand: 'bg-brand-muted text-brand-text',
};
export function Pill({ tone = 'neutral', children }: { tone?: keyof typeof tones; children: ReactNode }) {
    return <span className={'inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-semibold ' + tones[tone]}>{children}</span>;
}
