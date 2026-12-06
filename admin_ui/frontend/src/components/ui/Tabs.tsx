import { useId, useRef, type ReactNode } from 'react';
import { focusRing } from './fieldControl';

interface Props {
    tabs: { id: string; label: ReactNode }[];
    value: string;
    onChange: (id: string) => void;
    label?: string;
    children?: ReactNode;
}

export function Tabs({ tabs, value, onChange, label = 'Sections', children }: Props) {
    const prefix = useId();
    const list = useRef<HTMLDivElement>(null);
    return <>
        <div ref={list} role="tablist" aria-label={label} className="flex gap-1 overflow-x-auto border-b">
            {tabs.map((tab, index) => {
                const active = tab.id === value;
                return <button type="button" role="tab" key={tab.id} id={prefix + '-tab-' + tab.id}
                    aria-selected={active} aria-controls={prefix + '-panel-' + tab.id} tabIndex={active ? 0 : -1}
                    className={'shrink-0 border-b-2 px-3 py-2 text-sm font-medium ' + focusRing + ' ' +
                        (active ? 'border-brand-text text-foreground' : 'border-transparent text-muted-foreground')}
                    onClick={() => onChange(tab.id)} onKeyDown={event => {
                        const next: Record<string, number> = { ArrowLeft: (index + tabs.length - 1) % tabs.length,
                            ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1 };
                        if (!(event.key in next)) return;
                        event.preventDefault();
                        const target = next[event.key];
                        list.current?.querySelectorAll('button')[target]?.focus();
                        onChange(tabs[target].id);
                    }}>{tab.label}</button>;
            })}
        </div>
        {tabs.map(tab => <div role="tabpanel" key={tab.id} id={prefix + '-panel-' + tab.id}
            aria-labelledby={prefix + '-tab-' + tab.id} hidden={value !== tab.id} tabIndex={0} className={focusRing}>
            {value === tab.id && children}
        </div>)}
    </>;
}
