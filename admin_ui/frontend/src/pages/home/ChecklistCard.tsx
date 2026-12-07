import { CheckCircle2, Circle } from 'lucide-react';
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
    if (value.dismissed || !value.items.some(i => i.id !== 'chat' && i.state === 'todo'))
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
                {value.items.filter(item => item.state !== 'unknown' && (item.id !== 'chat' || canEdit)).map(item => {
                    const Icon = item.state === 'done' ? CheckCircle2 : Circle;
                    return (
                        <li key={item.id} className="flex items-center gap-3 py-2">
                            <Icon
                                size={17}
                                aria-label={item.state === 'done' ? 'Complete' : 'To do'}
                                className={
                                    item.state === 'done' ? 'text-success' : 'text-muted-foreground'
                                }
                            />
                            <div>
                                <span className="text-sm font-medium">{item.label}</span>
                                <p className="text-xs text-muted-foreground">
                                    {item.detail}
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
