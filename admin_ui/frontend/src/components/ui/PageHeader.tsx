import type { ReactNode } from 'react';
export function PageHeader({ eyebrow, title, description, actions, readiness }: {
    eyebrow?: ReactNode; title: ReactNode; description?: ReactNode;
    /** Right-aligned on the title row. */
    actions?: ReactNode;
    /** One line under the title; `action` sits at its end (e.g. "View checks ↗"). */
    readiness?: {label: string; facts: readonly string[]; ready?: boolean; action?: ReactNode;
        /** @deprecated Not rendered: page headers carry no help glyph (R3). Drop when touching the caller. */
        help?: string};
}) {
    return <div className="min-w-0">
        {eyebrow && <p className="text-xs font-medium text-brand-text">{eyebrow}</p>}
        <div data-page-title-row className="flex flex-wrap items-start justify-between gap-4">
            <h1 className="min-w-0 text-2xl font-semibold tracking-tight">{title}</h1>
            {actions && <div className="ml-auto flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
        </div>
        {description && <p className="mt-1 text-sm text-muted-foreground tabular-nums">{description}</p>}
        {readiness && <div data-readiness className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground tabular-nums">
            <span aria-hidden="true" className={`h-2 w-2 rounded-full ${readiness.ready === true ? 'bg-success' : readiness.ready === false ? 'bg-destructive' : 'bg-muted-foreground'}`}/>
            <span>{readiness.label}</span>{readiness.facts.map((fact,index)=><span key={index} className="inline-flex gap-2"><span aria-hidden="true">·</span><span>{fact}</span></span>)}
            {readiness.action}
        </div>}
    </div>;
}
