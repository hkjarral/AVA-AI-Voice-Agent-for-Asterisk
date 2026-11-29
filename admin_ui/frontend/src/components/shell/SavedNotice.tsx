import { createContext, useContext, useEffect, useRef } from 'react';
import type { SaveResult } from '../../hooks/useSettingsForm';
import { notify } from '../ui/notify';

// Undefined means a legacy SaveBar outside the settings template. The footer
// keeps Reset available without changing the header; navigation keeps draft guards.
export const SettingsNoticeContext = createContext<{footer: HTMLElement | null; navigate: (to: string) => void} | undefined>(undefined);

// A result is announced once, even when an editor bar and a list receipt share it.
const announced = new WeakSet<SaveResult>();

export function useSavedNotice(result: SaveResult | undefined, eligible: boolean, hint?: string) {
    const context = useContext(SettingsNoticeContext);
    const previous = useRef(result);
    useEffect(() => {
        if (!result) {previous.current = result; return;}
        if (previous.current === result || !eligible) return;
        previous.current = result;
        if (announced.has(result)) return;
        announced.add(result);
        const revision = result.revision ?? result.revisions?.[0]?.rev;
        const unrecorded = result.history === 'unavailable';
        const message = ['Saved', unrecorded ? 'History could not be recorded' : null, hint].filter(Boolean).join(' · ');
        notify('success', message, {record: false, navigate: context?.navigate,
            ...(!unrecorded && revision != null ? {href: `/changes?rev=${revision}`, hrefLabel: 'Recorded in Change History'} : {})});
    }, [result, eligible, hint, context]);
    return context?.footer;
}
