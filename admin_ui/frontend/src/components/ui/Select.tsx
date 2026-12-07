import { forwardRef, type ComponentPropsWithoutRef } from 'react';
import { twMerge } from 'tailwind-merge';
import { focusRing, inputStyle, useFieldControl } from './fieldControl';

export const Select = forwardRef<HTMLSelectElement, ComponentPropsWithoutRef<'select'>>(
    function Select({ className, ...props }, ref) {
        return <select ref={ref} {...props} {...useFieldControl(props)} className={twMerge(inputStyle, focusRing, className)} />;
    }
);
