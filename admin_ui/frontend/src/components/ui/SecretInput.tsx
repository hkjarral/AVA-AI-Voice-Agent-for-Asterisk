import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { TextInput } from './TextInput';
import { Button } from './Button';
import { FormLabel } from './FormComponents';
import { envString, isSecretMarker, type EnvValue } from '../../utils/envValue';

type Props = {
    id?: string;
    name: string;
    value: EnvValue;
    onChange: (replacement: string) => void;
    label?: string;
    placeholder?: string;
    tooltip?: string;
    hideLabel?: boolean;
};

export function SecretInput({ id: explicitId, name, value, onChange, label = name, placeholder, tooltip, hideLabel }: Props) {
    const generatedId = useId();
    const id = explicitId ?? `secret-${encodeURIComponent(name)}-${generatedId}`;
    const captionId = `${id}-caption`;
    const actionId = `${id}-action`;
    const [editing, setEditing] = useState(false);
    const input = useRef<HTMLInputElement>(null);
    const marked = isSecretMarker(value);
    const action = marked && value.set ? 'Replace' : 'Add';
    // Remask during commit, before a delayed reset can overwrite an explicit
    // Add/Replace click on the committed control.
    useLayoutEffect(() => {
        if (marked) setEditing(false);
    }, [marked, name]);
    useEffect(() => {
        if (editing) input.current?.focus();
    }, [editing]);
    return (
        <div className="min-w-0 flex-1">
            {!hideLabel && <div id={captionId}><FormLabel htmlFor={id} tooltip={tooltip}>{label}</FormLabel></div>}
            {marked && !editing ? (
                <div className="flex h-9 items-center gap-3">
                    <span className="text-sm text-muted-foreground">{value.set ? 'Set' : 'Not set'}</span>
                    <Button variant="secondary" size="sm" id={actionId} aria-label={`${action} ${label}`}
                        onClick={() => setEditing(true)}>{action}</Button>
                </div>
            ) : (
                <TextInput id={id} ref={input} type="password" aria-label={label} name={name} autoComplete="new-password"
                    className="h-9"
                    placeholder={placeholder} value={envString(value)} onChange={event => onChange(event.target.value)} />
            )}
        </div>
    );
}
