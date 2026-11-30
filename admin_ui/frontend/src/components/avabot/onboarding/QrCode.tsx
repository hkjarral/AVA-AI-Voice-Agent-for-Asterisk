import { useMemo } from 'react';
import { qrMatrix } from '../../../utils/qrCode';

/** A QR code drawn on this page; the encoded link is in `data-value` and the title. */
export default function QrCode({value, label, size = 168}: {value: string; label: string; size?: number}) {
    const path = useMemo(() => {
        try {
            const matrix = qrMatrix(value);
            let d = '';
            matrix.forEach((row, y) => row.forEach((dark, x) => { if (dark) d += `M${x + 4},${y + 4}h1v1h-1z`; }));
            return {d, extent: matrix.length + 8};
        } catch { return null; }
    }, [value]);
    if (!path) return null;
    return <svg role="img" aria-label={label} data-value={value} viewBox={`0 0 ${path.extent} ${path.extent}`} width={size} height={size}
        shapeRendering="crispEdges" className="rounded-md">
        <title>{value}</title>
        {/* Always dark on light, also in the dark theme, so phone cameras read it. */}
        <rect width={path.extent} height={path.extent} fill="#ffffff"/>
        <path d={path.d} fill="#000000"/>
    </svg>;
}
