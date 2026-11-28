import HelpTooltip from '../ui/HelpTooltip';
export interface PeriodChipsProps<T extends string> {
    label: string;
    value: T;
    options: readonly { value: T; label: string }[];
    onChange: (value: T) => void;
    help: string;
    disabled?: boolean;
}
export function PeriodChips<T extends string>({
    label,
    value,
    options,
    onChange,
    help,
    disabled = false,
}: PeriodChipsProps<T>) {
    return (
        <div className="flex flex-wrap items-center gap-1">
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
            <HelpTooltip ariaLabel={`${label} help`} content={help} />
        </div>
    );
}
