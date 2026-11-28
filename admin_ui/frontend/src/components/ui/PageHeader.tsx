import type { ReactNode } from 'react';
import HelpTooltip from './HelpTooltip';
export function PageHeader({ eyebrow, title, description, actions, readiness }: {
    eyebrow?: ReactNode; title: ReactNode; description?: ReactNode; actions?: ReactNode;
    readiness?: {label: string; facts: readonly string[]; help: string; ready?: boolean};
}) {
    return <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
            {eyebrow && <p className="text-xs font-semibold text-brand-text">{eyebrow}</p>}
            <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
            {description && <p className="mt-1 text-sm text-muted-foreground tabular-nums">{description}</p>}
            {readiness && <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground tabular-nums">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${readiness.ready === true ? 'bg-success' : readiness.ready === false ? 'bg-destructive' : 'bg-muted-foreground'}`}/>
                <span>{readiness.label}</span>{readiness.facts.map((fact,index)=><span key={index} className="inline-flex gap-2"><span aria-hidden="true">·</span><span>{fact}</span></span>)}
                <HelpTooltip content={readiness.help} ariaLabel="Readiness help"/>
            </div>}
        </div>
        {actions}
    </div>;
}
