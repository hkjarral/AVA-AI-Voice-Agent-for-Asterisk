import type { ReactNode } from 'react';
import { twMerge } from 'tailwind-merge';

export function Card({ title, description, actions, children, className }: {
    title?: ReactNode; description?: ReactNode; actions?: ReactNode; children?: ReactNode; className?: string;
}) {
    return <div className={twMerge('min-w-0 rounded-xl border bg-surface-1 text-foreground', className)}>
        {(title || description || actions) && <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
            <div>{title && <h2 className="text-sm font-semibold">{title}</h2>}
                {description && <p className="text-sm text-muted-foreground">{description}</p>}</div>
            {actions}
        </div>}
        {children != null && <div className="p-4">{children}</div>}
    </div>;
}
