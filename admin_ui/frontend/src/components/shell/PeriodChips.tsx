export interface PeriodChipsProps<T extends string> {
    label: string;
    value: T;
    options: readonly { value: T; label: string }[];
    onChange: (value: T) => void;
    /** @deprecated Not rendered: chips carry no help glyph (R3). New code uses `components/ui/PeriodChips`. */
    help?: string;
    disabled?: boolean;
}
export function PeriodChips<T extends string>({
    label,
    value,
    options,
    onChange,
    disabled = false,
}: PeriodChipsProps<T>) {
    return (
        <div role="group" aria-label={label} className="flex flex-wrap rounded-md border p-1">
            {options.map(option => (
                <button
                    key={option.value}
                    type="button"
                    disabled={disabled}
                    aria-pressed={value === option.value}
                    onClick={() => onChange(option.value)}
                    className={`rounded px-2 py-1 text-xs tabular-nums focus-visible:outline focus-visible:outline-brand-text disabled:opacity-50 ${value === option.value ? 'bg-accent font-semibold' : ''}`}
                >
                    {option.label}
                </button>
            ))}
        </div>
    );
}
