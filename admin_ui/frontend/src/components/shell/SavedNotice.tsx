import { createContext, useContext, useEffect, useRef } from 'react';
import { X } from 'lucide-react';
import { toast } from 'sonner';
import type { SaveResult } from '../../hooks/useSettingsForm';

// Undefined means a legacy SaveBar outside the settings template. The footer
// keeps Reset available without changing the header; navigation keeps draft guards.
export const SettingsNoticeContext = createContext<{footer: HTMLElement | null; navigate: (to: string) => void} | undefined>(undefined);

export function useSavedNotice(result: SaveResult | undefined, eligible: boolean, hint?: string) {
    const context = useContext(SettingsNoticeContext);
    const previous = useRef(result);
    useEffect(() => {
        if (!result || context === undefined) {previous.current = result; return;}
        if (previous.current === result || !eligible) return;
        previous.current = result;
        const revision = result.revision ?? result.revisions?.[0]?.rev;
        toast.custom(id => <div role="status" aria-live="polite" className="flex w-full items-start gap-4 rounded-lg border border-border bg-card p-4 text-sm text-card-foreground shadow-lg">
            <div>Saved. {result.history === 'unavailable' ? <span>History could not be recorded.</span> :
                revision != null ? <a className="text-brand-text underline" href={`/changes?rev=${revision}`} onClick={event => {
                    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                    event.preventDefault();
                    context.navigate(`/changes?rev=${revision}`);
                }}>Recorded in Change History</a> : null}
                {hint && <span> · {hint}</span>}
            </div>
            <button type="button" aria-label="Close saved notice" title="Close saved notice" onClick={() => toast.dismiss(id)} className="ml-auto shrink-0 rounded p-1 hover:bg-accent"><X size={16}/></button>
        </div>, {duration: 6000, position: 'bottom-right'});
    }, [result, eligible, hint, context]);
    return context?.footer;
}
