// Human-readable dates for operator-facing text; never show a raw ISO timestamp.
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
type DateInput = string | number | Date | null | undefined;
interface Options { utc?: boolean }

function toDate(value: DateInput): Date | null {
    if (value === null || value === undefined || value === '') return null;
    const date = value instanceof Date ? value : new Date(value);
    return Number.isFinite(date.getTime()) ? date : null;
}
function parts(date: Date, utc = false) {
    return utc
        ? { day: date.getUTCDate(), month: date.getUTCMonth(), year: date.getUTCFullYear() }
        : { day: date.getDate(), month: date.getMonth(), year: date.getFullYear() };
}

/** "3 Oct 2026"; empty string when the value is not a valid date. */
export function formatDateHuman(value: DateInput, { utc = false }: Options = {}): string {
    const date = toDate(value);
    if (!date) return '';
    const { day, month, year } = parts(date, utc);
    return `${day} ${MONTHS[month]} ${year}`;
}

/** "17–23 Nov", "28 Nov – 4 Dec" or "29 Dec 2026 – 4 Jan 2027"; end defaults to start + 6 days. */
export function formatWeekRange(start: DateInput, end?: DateInput, { utc = false }: Options = {}): string {
    const from = toDate(start);
    if (!from) return '';
    const to = toDate(end) ?? new Date(from.getTime() + 6 * 86_400_000);
    const a = parts(from, utc);
    const b = parts(to, utc);
    if (a.year !== b.year) return `${a.day} ${MONTHS[a.month]} ${a.year} – ${b.day} ${MONTHS[b.month]} ${b.year}`;
    if (a.month !== b.month) return `${a.day} ${MONTHS[a.month]} – ${b.day} ${MONTHS[b.month]}`;
    return `${a.day}–${b.day} ${MONTHS[a.month]}`;
}

/** "8s ago", "5 min ago", "3 h ago", "3 d ago"; empty string for an invalid value. */
export function formatAgo(value: DateInput, now: number = Date.now()): string {
    const date = toDate(value);
    if (!date) return '';
    const seconds = Math.max(0, Math.floor((now - date.getTime()) / 1000));
    if (seconds < 60) return `${seconds}s ago`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
    if (seconds < 86_400) return `${Math.floor(seconds / 3600)} h ago`;
    return `${Math.floor(seconds / 86_400)} d ago`;
}

/** Call duration as "02:36", or "1:02:05" from one hour. */
export function formatClockDuration(seconds: number): string {
    const total = Math.max(0, Math.round(seconds));
    const pad = (n: number) => String(n).padStart(2, '0');
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}
