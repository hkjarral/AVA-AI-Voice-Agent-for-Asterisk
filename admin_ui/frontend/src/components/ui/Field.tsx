import { isValidElement, useId, type ComponentProps, type ReactNode } from 'react';
import HelpTooltip from './HelpTooltip';
import { FieldContext } from './fieldControl';

interface Props {
    label: ReactNode;
    htmlFor?: string;
    help?: ReactNode;
    helpLink?: string;
    helpLinkText?: string;
    hint?: ReactNode;
    error?: ReactNode;
    className?: string;
    children: ReactNode;
}

export function Field({ label, htmlFor, help, helpLink, helpLinkText, hint, error, className, children }: Props) {
    const generated = useId();
    const id = htmlFor ?? (isValidElement<ComponentProps<'input'>>(children) ? children.props.id : undefined) ?? generated;
    const hintId = hint ? id + '-hint' : undefined;
    const errorId = error ? id + '-error' : undefined;
    return <div className={className ?? 'space-y-1.5'}>
        <div className="flex items-center gap-1.5">
            <label htmlFor={id} className="text-sm font-medium">{label}</label>
            {help && <HelpTooltip content={help} link={helpLink} linkText={helpLinkText}
                ariaLabel={typeof label === 'string' ? 'Help for ' + label : 'Help for this field'} />}
        </div>
        <FieldContext.Provider value={{ id, describedBy: [hintId, errorId].filter(Boolean).join(' '), invalid: Boolean(error) }}>
            {children}
        </FieldContext.Provider>
        {hint && <div id={hintId} className="text-xs text-muted-foreground">{hint}</div>}
        {error && <div id={errorId} role="alert" className="text-sm text-danger">{error}</div>}
    </div>;
}
