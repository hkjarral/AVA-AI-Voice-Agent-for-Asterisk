// Small display helpers shared by the System pages (Docker, Models, Updates, Environment).

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

// base 1024 for host/psutil figures; 1000 for Docker CLI sizes, which are decimal.
export function formatBytes(bytes: number | null | undefined, base: 1000 | 1024 = 1024): string {
    if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return 'unknown';
    let value = bytes;
    let unit = 0;
    while (value >= base && unit < UNITS.length - 1) { value /= base; unit += 1; }
    return `${value >= 10 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${UNITS[unit]}`;
}

// Docker CLI sizes ("7.103GB", "288.3kB (100%)") to bytes; null when unreadable.
export function parseDockerSize(text: string | null | undefined): number | null {
    const match = /^\s*([\d.]+)\s*([kmgt]?b)/i.exec(text || '');
    if (!match) return null;
    const power = ['b', 'kb', 'mb', 'gb', 'tb'].indexOf(match[2].toLowerCase());
    return Number(match[1]) * 1000 ** power;
}

export function formatDuration(seconds: number | null | undefined): string {
    if (seconds === null || seconds === undefined || seconds < 0) return '—';
    const s = Math.floor(seconds);
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    if (d > 0) return `${d} d ${h} h`;
    if (h > 0) return `${h} h ${m} min`;
    if (m > 0) return `${m} min`;
    return `${s} s`;
}

// "6 h ago" from an ISO time; accepts Docker's nanosecond precision. null input → "unknown".
export function relativeTime(iso: string | null | undefined, now: number = Date.now()): string {
    if (!iso) return 'unknown';
    const when = Date.parse(iso.replace(/(\.\d{3})\d+/, '$1'));
    if (Number.isNaN(when)) return 'unknown';
    const diff = Math.max(0, Math.round((now - when) / 1000));
    if (diff < 60) return `${diff} s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
    return `${Math.floor(diff / 86400)} d ago`;
}

export function formatDate(iso: string | null | undefined): string {
    if (!iso) return 'unknown';
    const when = Date.parse(iso.replace(/(\.\d{3})\d+/, '$1'));
    if (Number.isNaN(when)) return 'unknown';
    return new Date(when).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}
