import { forwardRef, type ComponentPropsWithoutRef } from 'react';
import { twMerge } from 'tailwind-merge';
import { focusRing, inputStyle, useFieldControl } from './fieldControl';

export const TextArea = forwardRef<HTMLTextAreaElement, ComponentPropsWithoutRef<'textarea'>>(
    function TextArea({ className, ...props }, ref) {
        return <textarea ref={ref} {...props} {...useFieldControl(props)}
            className={twMerge(inputStyle, 'min-h-[4.5rem] resize-y', focusRing, className)} />;
    }
);
