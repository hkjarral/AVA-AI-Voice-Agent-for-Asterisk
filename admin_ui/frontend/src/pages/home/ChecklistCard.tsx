import { CheckCircle2, Circle, CircleHelp } from 'lucide-react';
import { Link } from 'react-router-dom';
import { Button, Card } from '../../components/ui';
import type { Checklist } from './types';

export function ChecklistCard({
    value,
    canEdit,
    dismiss,
    busy,
}: {
    value: Checklist;
    canEdit: boolean;
    dismiss: () => void;
    busy: boolean;
}) {
    if (value.dismissed || value.items.filter(i => i.id !== 'chat').every(i => i.state === 'done'))
        return null;
    return (
        <Card
            title="Getting started"
            actions={
                canEdit && (
                    <Button size="sm" variant="ghost" loading={busy} onClick={dismiss}>
                        Dismiss checklist
                    </Button>
                )
            }
        >
            <ul className="divide-y">
                {value.items.map(item => {
                    const Icon =
                        item.state === 'done'
                            ? CheckCircle2
                            : item.state === 'unknown'
                              ? CircleHelp
                              : Circle;
                    return (
                        <li key={item.id} className="flex items-center gap-3 py-2">
                            <Icon
                                size={17}
                                aria-label={
                                    item.state === 'done'
                                        ? 'Complete'
                                        : item.state === 'todo'
                                          ? 'To do'
                                          : 'Unknown'
                                }
                                className={
                                    item.state === 'done' ? 'text-success' : 'text-muted-foreground'
                                }
                            />
                            <div>
                                <span className="text-sm font-medium">{item.label}</span>
                                <p className="text-xs text-muted-foreground">
                                    {item.state === 'unknown'
                                        ? 'Available after setup'
                                        : item.detail}
                                </p>
                            </div>
                            {canEdit && item.state === 'todo' && (
                                <Link
                                    className="ml-auto text-sm text-brand-text underline"
                                    to={item.href}
                                >
                                    Set up
                                </Link>
                            )}
                        </li>
                    );
                })}
            </ul>
        </Card>
    );
}
