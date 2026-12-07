import type { ReactNode } from 'react';
import { twMerge } from 'tailwind-merge';

/** Card title with optional right-aligned meta (period chips, "All time", "4 configured"). No glyph slot. */
export function CardHeader({ title, meta }: { title: ReactNode; meta?: ReactNode }) {
    return <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
        <h2 className="min-w-0 text-sm font-medium">{title}</h2>
        {meta !== undefined && <div className="shrink-0 text-xs text-muted-foreground tabular-nums">{meta}</div>}
    </div>;
}

/** The card's single muted footnote line, pinned to the bottom. */
export function CardFootnote({ children }: { children: ReactNode }) {
    return <p className="mt-auto pt-3 text-xs text-muted-foreground tabular-nums">{children}</p>;
}

/** A figure with its caption beneath, or beside it with `inline` ("2 Active"). */
export function Figure({ value, caption, inline = false, size = 'md', className }: {
    value: ReactNode; caption: ReactNode; inline?: boolean; size?: 'lg' | 'md' | 'sm'; className?: string;
}) {
    const figure = { lg: 'text-4xl', md: 'text-2xl', sm: 'text-xl' }[size];
    return <div className={twMerge(inline ? 'flex min-w-0 items-baseline gap-2' : 'min-w-0', className)}>
        <div className={`${figure} font-semibold leading-tight tracking-tight tabular-nums`}>{value}</div>
        <div className={`${inline ? '' : 'mt-1 '}text-xs text-muted-foreground`}>{caption}</div>
    </div>;
}

/** Compact summary card: header, content, one footnote line. */
export function SummaryCard({ title, meta, footnote, children, className }: {
    title: string; meta?: ReactNode; footnote?: ReactNode; children?: ReactNode; className?: string;
}) {
    return <section aria-label={title} className={twMerge('flex min-h-[176px] min-w-0 flex-col rounded-xl border bg-card p-4 text-card-foreground', className)}>
        <CardHeader title={title} meta={meta} />
        {children}
        {footnote !== undefined && <CardFootnote>{footnote}</CardFootnote>}
    </section>;
}
