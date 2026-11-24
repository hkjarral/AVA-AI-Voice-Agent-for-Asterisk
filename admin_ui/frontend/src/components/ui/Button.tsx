import { forwardRef, type ComponentPropsWithoutRef } from 'react';
import { LoaderCircle } from 'lucide-react';
import { twMerge } from 'tailwind-merge';
import { focusRing } from './fieldControl';

const variants = {
    primary: 'border-transparent bg-brand text-brand-foreground hover:brightness-105',
    secondary: 'border-border bg-surface-1 text-foreground hover:bg-surface-2',
    ghost: 'border-transparent text-foreground hover:bg-surface-2',
    danger: 'border-danger bg-danger-muted text-danger hover:border-current',
};

interface Props extends ComponentPropsWithoutRef<'button'> {
    variant?: keyof typeof variants;
    size?: 'sm' | 'md';
    loading?: boolean;
}

export const Button = forwardRef<HTMLButtonElement, Props>(function Button(
    { variant = 'primary', size = 'md', loading = false, disabled, type = 'button', children, className, ...props }, ref
) {
    return <button {...props} ref={ref} type={type} disabled={loading || disabled} aria-busy={loading || undefined}
        className={twMerge('inline-flex items-center justify-center gap-2 rounded-lg border font-medium disabled:cursor-not-allowed disabled:opacity-60',
            variants[variant], size === 'sm' ? 'px-2 py-1 text-xs' : 'px-3 py-1.5 text-sm', focusRing, className)}>
        {loading && <LoaderCircle aria-hidden="true" className="h-4 w-4 motion-safe:animate-spin" />}{children}
    </button>;
});
