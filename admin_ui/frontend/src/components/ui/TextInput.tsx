import { forwardRef, type ComponentPropsWithoutRef } from 'react';
import { twMerge } from 'tailwind-merge';
import { focusRing, inputStyle, useFieldControl } from './fieldControl';

export const TextInput = forwardRef<HTMLInputElement, ComponentPropsWithoutRef<'input'>>(
    function TextInput({ className, type = 'text', ...props }, ref) {
        const field = useFieldControl(props);
        const native = ['checkbox', 'radio', 'range', 'file', 'color', 'hidden'].includes(type);
        return <input ref={ref} type={type} {...props} {...field}
            className={twMerge(native ? 'accent-brand-text' : inputStyle, ['number','time','date','datetime-local','month','week'].includes(type) ? 'tabular-nums' : '', focusRing, className)} />;
    }
);
