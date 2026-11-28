import {Link} from 'react-router-dom';
import {createPortal} from 'react-dom';
import type {SaveResult} from '../../hooks/useSettingsForm';
import {Button} from './Button';
import {useSavedNotice} from '../shell/SavedNotice';

type ApplyHint = 'Applies immediately' | 'Applies to new calls' | 'Restart needed' | 'Restart needed, waits for active calls';

function applyAdvice(plan: SaveResult['applyPlan']): ApplyHint | undefined {
    if (!plan) return undefined;
    const restarts = plan.steps.filter(step => step.kind === 'restart');
    if (restarts.length) return restarts.every(step => step.waitsForCalls) ? 'Restart needed, waits for active calls' : 'Restart needed';
    return plan.steps.length ? 'Applies to new calls' : 'Applies immediately';
}

type Props = {
    dirty: boolean; saving: boolean; receiptOnly?: boolean; disabled?: boolean; error?: unknown; lastResult?: SaveResult;
    applyHint?: ApplyHint; onSave: () => void; onReset: () => void;
};

export function SaveBar({dirty, saving, disabled, error, lastResult, receiptOnly, applyHint, onSave, onReset}: Props) {
    const hint = applyAdvice(lastResult?.applyPlan) ?? applyHint;
    const revision = lastResult?.revision ?? lastResult?.revisions?.[0]?.rev;
    const footer = useSavedNotice(lastResult, !dirty && !saving && error == null, hint);
    const reset = !receiptOnly && dirty ? <Button variant="secondary" disabled={saving} onClick={onReset}>Reset</Button> : null;
    return <div className="flex max-w-full flex-wrap items-center gap-3" data-settings-save={receiptOnly ? undefined : true}>
        <div className="min-w-0 text-sm">
            {error != null && <p role="alert" className="text-danger">{error instanceof Error ? error.message : 'Could not save settings.'}</p>}
            {footer === undefined && <div role="status" aria-live="polite">
                {lastResult && !dirty && <p>Saved.{lastResult.history === 'unavailable' ? ' History could not be recorded.' :
                    revision ? <> <Link className="text-brand-text underline" to={`/changes?rev=${revision}`}>Recorded in Change History</Link></> : null}</p>}
                {hint && <p className="text-muted-foreground">{hint}</p>}
            </div>}
        </div>
        {footer === undefined ? reset : footer && reset ? createPortal(reset, footer) : null}
        {!receiptOnly && <Button loading={saving} disabled={!dirty || disabled} onClick={onSave}>Save Changes</Button>}
    </div>;
}
