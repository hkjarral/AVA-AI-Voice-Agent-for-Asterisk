import {useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode} from 'react';

/** A controlled, non-modal popup shared by shell actions. */
export function ControlledPopover({open,onOpenChange,label,title,trigger,children}: {
    open: boolean; onOpenChange: (open: boolean) => void; label: string; title?: string;
    trigger: ReactNode; children: ReactNode;
}) {
    const id = useId();
    const root = useRef<HTMLDivElement>(null);
    const button = useRef<HTMLButtonElement>(null);
    const panel = useRef<HTMLDivElement>(null);
    const wasOpen = useRef(false);
    const [left,setLeft] = useState<number>();
    const change = useRef(onOpenChange);
    change.current = onOpenChange;
    useLayoutEffect(() => {
        if (!open) return;
        const position = () => {
            if (!root.current || !panel.current) return;
            const anchor = root.current.getBoundingClientRect();
            const width = panel.current.offsetWidth || Math.min(384, window.innerWidth - 32);
            const viewportLeft = Math.max(16, Math.min(anchor.right - width, window.innerWidth - width - 16));
            setLeft(viewportLeft - anchor.left);
        };
        position();
        window.addEventListener('resize',position);
        window.addEventListener('scroll',position,true);
        return () => {window.removeEventListener('resize',position);window.removeEventListener('scroll',position,true);};
    }, [open]);
    useEffect(() => {
        if (!open) {
            if (wasOpen.current) button.current?.focus();
            wasOpen.current = false;
            return;
        }
        wasOpen.current = true;
        panel.current?.focus();
        const outside = (event: PointerEvent) => {
            if (!root.current?.contains(event.target as Node)) change.current(false);
        };
        const escape = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {event.preventDefault(); change.current(false);}
        };
        document.addEventListener('pointerdown', outside);
        document.addEventListener('keydown', escape);
        return () => {document.removeEventListener('pointerdown', outside); document.removeEventListener('keydown', escape);};
    }, [open]);
    return <div ref={root} className="relative" onBlur={event => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget as Node)) onOpenChange(false);
    }}>
        <button ref={button} type="button" aria-label={label} title={title ?? label} aria-expanded={open} aria-controls={id} aria-haspopup="dialog"
            className="relative rounded-md p-2 hover:bg-accent hover:text-accent-foreground" onClick={() => onOpenChange(!open)}>{trigger}</button>
        {open && <div id={id} ref={panel} role="dialog" aria-label={label} tabIndex={-1} style={left === undefined ? undefined : {left,right:'auto'}} className="absolute right-0 z-50 mt-2 max-h-[70vh] w-96 max-w-[calc(100vw-32px)] overflow-auto rounded-lg border border-border bg-card p-4 text-card-foreground shadow-lg focus:outline-none">{children}</div>}
    </div>;
}
