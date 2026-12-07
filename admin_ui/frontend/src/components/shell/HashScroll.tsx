import { useLayoutEffect } from 'react';
import { useLocation } from 'react-router-dom';

/** Wait for lazy pages and data-backed sections before following a fragment. */
export function HashScroll() {
    const { pathname, search, hash } = useLocation();
    useLayoutEffect(() => {
        if (!hash) return;
        let id: string;
        try { id = decodeURIComponent(hash.slice(1)); } catch { return; }
        if (!id) return;
        let cancelled = false;
        const observer = new MutationObserver(scroll);
        function scroll() {
            if (cancelled) return;
            const target = document.getElementById(id);
            if (!target) return;
            target.scrollIntoView?.({ block: 'start' });
            observer.disconnect();
            cancelled = true;
        }
        observer.observe(document.body, { childList: true, subtree: true });
        scroll();
        return () => { cancelled = true; observer.disconnect(); };
    }, [pathname, search, hash]);
    return null;
}
