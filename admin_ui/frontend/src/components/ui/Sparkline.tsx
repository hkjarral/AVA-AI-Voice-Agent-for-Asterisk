export function Sparkline({ values, label }: { values: number[]; label?: string }) {
    const points = values.filter(Number.isFinite);
    if (!points.length) return null;
    const min = Math.min(...points);
    const max = Math.max(...points);
    const y = (n: number) => max === min ? 15 : 28 - 26 * (n - min) / (max - min);
    return <svg viewBox="0 0 100 30" preserveAspectRatio="none" role="img"
        aria-label={label ?? 'Trend: ' + points.join(', ')} className="mt-1 h-8 w-full text-brand-text">
        {points.length === 1 ? <circle cx="50" cy="15" r="2" fill="currentColor" /> :
            <polyline points={points.map((n, i) => (2 + 96 * i / (points.length - 1)) + ',' + y(n)).join(' ')}
                fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />}
    </svg>;
}
