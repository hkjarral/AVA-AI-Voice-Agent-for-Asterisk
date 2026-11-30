import { useEffect, useRef, useState } from 'react';

export const STILL_CONNECTING_MS = 90_000;

/** True once `since` is older than 90 s; null `since` means not waiting. */
export function useStillConnecting(since: number | null) {
    const [late, setLate] = useState(false);
    useEffect(() => {
        setLate(false);
        if (since === null) return;
        const timer = window.setTimeout(() => setLate(true), Math.max(0, since + STILL_CONNECTING_MS - Date.now()));
        return () => window.clearTimeout(timer);
    }, [since]);
    return late;
}

/** Moves on by itself when the channel becomes ready while this step is open (not when it was ready on arrival).
 * `ready` is null until the first status read, so a status that loads as ready does not count as a change. */
export function useAdvanceWhenReady(ready: boolean | null, onNext: () => void) {
    const was = useRef<boolean | null>(ready);
    const next = useRef(onNext);
    next.current = onNext;
    useEffect(() => {
        if (ready === null) return;
        if (ready && was.current === false) next.current();
        was.current = ready;
    }, [ready]);
}
