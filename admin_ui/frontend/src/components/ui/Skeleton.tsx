export function Skeleton({ lines = 3, label = "Loading…" }: { lines?: number; label?: string }) {
    return <div role="status" className="space-y-2 p-1"><span className="sr-only">{label}</span>
        {Array.from({ length: lines }, (_, index) => <div key={index} aria-hidden="true"
            className="h-3 rounded bg-surface-2 last:w-2/3 motion-safe:animate-pulse" />)}
    </div>;
}
