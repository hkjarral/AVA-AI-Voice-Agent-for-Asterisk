import type { ReactNode } from 'react';

export type DashboardCardProps = {
    title: string;
    description?: string;
    action?: ReactNode;
    children: ReactNode;
    className?: string;
    contentClassName?: string;
};

/** Shared summary geometry for Dashboard Overview and Live Topology. */
export default function DashboardCard({ title, description, action, children, className = '', contentClassName = '' }: DashboardCardProps) {
    return <section aria-label={title} className={`flex min-h-[232px] min-w-0 flex-col rounded-xl border border-border bg-card text-card-foreground ${className}`}>
        <div className="flex items-start justify-between gap-3 px-[17px] pt-4">
            <div className="min-w-0"><h2 className="text-sm font-semibold">{title}</h2>{description && <p className="mt-1 text-xs text-muted-foreground">{description}</p>}</div>
            {action}
        </div>
        <div className={`flex flex-1 flex-col px-[17px] pb-4 pt-3 ${contentClassName}`}>{children}</div>
    </section>;
}
