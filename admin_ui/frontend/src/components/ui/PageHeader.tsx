import type { ReactNode } from 'react';
export function PageHeader({ eyebrow, title, description, actions }: {
    eyebrow?: ReactNode; title: ReactNode; description?: ReactNode; actions?: ReactNode;
}) {
    return <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
            {eyebrow && <p className="text-xs font-semibold uppercase tracking-wider text-brand-text">{eyebrow}</p>}
            <h1 className="text-2xl font-bold tracking-tight">{title}</h1>
            {description && <p className="mt-1 text-sm text-muted-foreground">{description}</p>}
        </div>
        {actions}
    </div>;
}
