import { forwardRef, type ComponentPropsWithoutRef } from 'react';
import { twMerge } from 'tailwind-merge';
import { focusRing, useFieldControl } from './fieldControl';

export const Toggle = forwardRef<HTMLInputElement, Omit<ComponentPropsWithoutRef<'input'>, 'type'>>(
    function Toggle({ className, ...props }, ref) {
        return <input type="checkbox" role="switch" ref={ref} {...props} {...useFieldControl(props)}
            className={twMerge('relative h-5 w-9 flex-none cursor-pointer appearance-none rounded-full border border-muted-foreground bg-surface-2 before:absolute before:left-0.5 before:top-0.5 before:h-3.5 before:w-3.5 before:rounded-full before:bg-muted-foreground checked:border-brand-text checked:bg-brand checked:before:translate-x-4 checked:before:bg-brand-foreground disabled:cursor-not-allowed disabled:opacity-60 forced-colors:appearance-auto', focusRing, className)} />;
    }
);
