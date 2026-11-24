import { createContext, useContext, type AriaAttributes } from 'react';

export const FieldContext = createContext<{
    id: string;
    describedBy?: string;
    invalid?: boolean;
} | null>(null);

export function useFieldControl(props: AriaAttributes & { id?: string }) {
    const field = useContext(FieldContext);
    if (!field || (props.id && props.id !== field.id)) return {};
    return {
        id: field.id,
        'aria-invalid': field.invalid || props['aria-invalid'],
        'aria-describedby': [props['aria-describedby'], field.describedBy].filter(Boolean).join(' ') || undefined,
    };
}

export const focusRing = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand-text';
export const inputStyle = 'w-full min-w-0 rounded-lg border border-input bg-background px-3 py-2 text-sm text-foreground placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-danger';
