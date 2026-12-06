import {useEffect, useId} from 'react';
import {createPortal} from 'react-dom';
import type {SaveResult} from '../../hooks/useSettingsForm';
import {Button} from './Button';
import {useSavedNotice} from '../shell/SavedNotice';
import {notify} from './notify';

const reported = new WeakSet<object>();

type ApplyHint = 'Applies immediately' | 'Applies to new calls' | 'Restart needed' | 'Restart needed, waits for active calls';

function applyAdvice(plan: SaveResult['applyPlan']): ApplyHint | undefined {
    if (!plan) return undefined;
    const restarts = plan.steps.filter(step => step.kind === 'restart');
    if (restarts.length) return restarts.every(step => step.waitsForCalls) ? 'Restart needed, waits for active calls' : 'Restart needed';
    return plan.steps.length ? 'Applies to new calls' : 'Applies immediately';
}

type Props = {
    disabledReason?: string; dirty: boolean; saving: boolean; receiptOnly?: boolean; disabled?: boolean; error?: unknown; lastResult?: SaveResult;
    applyHint?: ApplyHint; onSave: () => void; onReset: () => void;
};

export function SaveBar({disabledReason, dirty, saving, disabled, error, lastResult, receiptOnly, applyHint, onSave, onReset}: Props) {
    const reasonId = useId();
    const hint = applyAdvice(lastResult?.applyPlan) ?? applyHint;
    const footer = useSavedNotice(lastResult, !dirty && !saving && error == null, hint);
    // Click results go to the shared toast and bell; the header row never changes shape.
    useEffect(() => {
        if (error == null || receiptOnly) return;
        if (typeof error === 'object') {if (reported.has(error)) return; reported.add(error);}
        notify('error', error instanceof Error ? error.message : 'Could not save settings.');
    }, [error, receiptOnly]);
    if (receiptOnly) return null;
    const reset = dirty ? <Button variant="secondary" disabled={saving} onClick={onReset}>Reset</Button> : null;
    return <div className="flex max-w-full flex-wrap items-center gap-3" data-settings-save>
        {footer === undefined ? reset : footer && reset ? createPortal(reset, footer) : null}
        {disabledReason && <p id={reasonId} className="text-sm text-destructive">{disabledReason}</p>}
        <Button aria-describedby={disabledReason ? reasonId : undefined} loading={saving} disabled={!dirty || disabled} onClick={onSave}>Save Changes</Button>
    </div>;
}
