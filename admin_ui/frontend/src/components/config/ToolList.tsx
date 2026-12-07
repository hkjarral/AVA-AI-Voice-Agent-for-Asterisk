import { StatusBadge } from '../ui';
import { ChevronRight } from 'lucide-react';
import { ToolSection, toolSections } from './toolSections';

export function ToolList({ config, query, onSelect }: { config: Record<string, { enabled?: boolean } | undefined>; query: string; onSelect: (section: ToolSection) => void }) {
    const items = toolSections.filter(tool => `${tool.title} ${tool.description} ${tool.key}`.toLowerCase().includes(query.trim().toLowerCase()));
    return (
        <div className="space-y-4">
            {['Call handling', 'Business', 'Optional providers'].map(group => {
                const entries = items.filter(tool => tool.group === group);
                if (!entries.length) return null;
                return (
                    <section key={group} aria-label={group}>
                        <h2 className="mb-1 text-xs font-medium text-muted-foreground">{group}</h2>
                        <div className="divide-y divide-border">
                            {entries.map(tool => {
                                // Match the form's defaults; calendars are opt-in.
                                const enabled = config[tool.key]?.enabled ?? !['google_calendar', 'microsoft_calendar', 'calendly_calendar'].includes(tool.key);
                                const Icon = tool.icon;
                                return (
                                    <div key={tool.key} className="flex items-center gap-3 py-3">
                                        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md border bg-secondary/40"><Icon className="h-4 w-4 text-muted-foreground" aria-hidden="true" /></span>
                                        <div className="min-w-0 flex-1">
                                            <h3 className="font-medium text-sm">{tool.title}</h3>
                                            <p className="text-xs text-muted-foreground">{tool.description}</p>
                                        </div>
                                        <StatusBadge tone={enabled ? 'completed' : 'neutral'}>{enabled ? 'Enabled' : 'Disabled'}</StatusBadge>
                                        <button type="button" onClick={() => onSelect(tool.key)} aria-label={`Configure ${tool.title}`} className="inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring">
                                            Configure <ChevronRight className="h-3 w-3" aria-hidden="true" />
                                        </button>
                                    </div>
                                );
                            })}
                        </div>
                    </section>
                );
            })}
            {items.length === 0 && <p className="text-sm text-muted-foreground">No built-in tools match this search.</p>}
        </div>
    );
}
