import { useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { useUiPreferences, type DashboardPeriod } from '../../lib/uiPreferences';
import { focusRing } from './fieldControl';

export type Period = DashboardPeriod;
export interface ChipOption<T extends string> {
    value: T; label: string;
    /** Optional decoration before the label, such as a status dot; keep it aria-hidden and repeat its meaning elsewhere. */
    adornment?: ReactNode;
}
export const PERIOD_OPTIONS: readonly ChipOption<Period>[] = [
    { value: '24h', label: '24h' },
    { value: '7d', label: '7d' },
    { value: '30d', label: '30d' },
    { value: 'all', label: 'All' },
];

/** Single-choice chip row (radio group). No help glyph: chips explain themselves. */
export function ChipGroup<T extends string>({ label, value, options, onChange, disabled = false }: {
    label: string; value: T | null | undefined; options: readonly ChipOption<T>[]; onChange: (value: T) => void; disabled?: boolean;
}) {
    const refs = useRef<(HTMLButtonElement | null)[]>([]);
    const selected = options.findIndex(option => option.value === value);
    const [focused, setFocused] = useState<number | null>(null);
    const focusable = focused ?? (selected < 0 ? 0 : selected);
    function move(event: KeyboardEvent, index: number) {
        const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
        const target = step ? (index + step + options.length) % options.length
            : event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : null;
        if (target === null) return;
        event.preventDefault();
        // Arrows move focus only; Enter, Space or a click commits (and saves) the choice.
        setFocused(target);
        refs.current[target]?.focus();
    }
    return <div role="radiogroup" aria-label={label} className="inline-flex shrink-0 rounded-md border p-1">
        {options.map((option, index) => {
            const checked = index === selected;
            return <button key={option.value} ref={node => { refs.current[index] = node; }} type="button" role="radio"
                aria-checked={checked} tabIndex={index === focusable ? 0 : -1} disabled={disabled}
                onClick={() => onChange(option.value)} onBlur={event => { if (!event.currentTarget.parentElement?.contains(event.relatedTarget as Node | null)) setFocused(null); }} onKeyDown={event => move(event, index)}
                className={`inline-flex items-center gap-1.5 rounded px-2 py-1 text-xs tabular-nums disabled:opacity-50 ${focusRing} ${checked ? 'bg-accent font-medium text-foreground' : 'text-muted-foreground hover:text-foreground'}`}>
                {option.adornment}{option.label}
            </button>;
        })}
    </div>;
}

interface PeriodChipsProps {
    label: string; value: Period; onChange: (value: Period) => void;
    /** Remember the choice per account under `periods.<storageKey>`; read it back with `useStoredPeriod`. */
    storageKey?: string; disabled?: boolean;
}
function StoredPeriodChips({ storageKey, onChange, ...props }: PeriodChipsProps & { storageKey: string }) {
    const { save } = useUiPreferences();
    return <ChipGroup {...props} options={PERIOD_OPTIONS} onChange={value => {
        onChange(value);
        void save({ periods: { [storageKey]: value } });
    }} />;
}
/** The shared period control: always 24h · 7d · 30d · All. */
export function PeriodChips({ storageKey, ...props }: PeriodChipsProps) {
    return storageKey ? <StoredPeriodChips storageKey={storageKey} {...props} /> : <ChipGroup {...props} options={PERIOD_OPTIONS} />;
}

/** The account's remembered period for `storageKey`; undefined until chosen (apply the page's own fallback). */
export function useStoredPeriod(storageKey: string) {
    const { preferences, loading, error } = useUiPreferences();
    return { period: preferences.periods?.[storageKey], loading, error };
}
