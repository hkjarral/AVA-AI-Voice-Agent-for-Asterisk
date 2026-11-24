export function Skeleton({ lines = 3 }: { lines?: number }) {
    return <div role="status" className="space-y-2 p-1"><span className="sr-only">Loading…</span>
        {Array.from({ length: lines }, (_, index) => <div key={index} aria-hidden="true"
            className="h-3 rounded bg-surface-2 last:w-2/3 motion-safe:animate-pulse" />)}
    </div>;
}
