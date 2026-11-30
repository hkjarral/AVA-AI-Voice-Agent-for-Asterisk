import { useEffect, useState } from 'react';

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
