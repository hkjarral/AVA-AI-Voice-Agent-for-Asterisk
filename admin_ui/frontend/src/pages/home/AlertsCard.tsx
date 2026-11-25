import {Link} from 'react-router-dom';
import { Button, Card, Pill } from '../../components/ui';
import type { Alert } from './types';

export function AlertsCard({
    rows,
    canEdit,
    acknowledge,
    busy,
}: {
    rows: Alert[];
    canEdit: boolean;
    acknowledge: (id: string) => void;
    busy: boolean;
}) {
    return (
        <Card title="Alerts">
            {rows.length === 0 ? (
                <p className="text-sm text-muted-foreground">No recent alerts.</p>
            ) : (
                <ul className="divide-y">
                    {rows.map(row => (
                        <li className="flex flex-wrap items-center gap-2 py-2" key={row.id}>
                            <Pill
                                tone={
                                    row.state === 'open'
                                        ? row.severity === 'danger'
                                            ? 'danger'
                                            : 'info'
                                        : 'neutral'
                                }
                            >
                                {row.state}
                            </Pill>
                            <div className="min-w-0 flex-1">
                                <p className="text-sm font-medium">{row.summary}</p>
                                <p className="text-xs text-muted-foreground">
                                    {row.subject} ·{' '}
                                    <time dateTime={row.last_seen}>
                                        {new Date(row.last_seen).toLocaleString()}
                                    </time>
                                </p>
                                {row.kind === 'chat_change' && <>
                                    <p className="text-sm">{row.detail}</p>
                                    <Link className="text-sm text-brand-text underline" to={row.href}>
                                        Review {row.subject}{canEdit ? ' and Undo' : ''}
                                    </Link>
                                </>}
                            </div>
                            {canEdit && row.state === 'open' && (
                                <Button
                                    size="sm"
                                    variant="secondary"
                                    disabled={busy}
                                    onClick={() => acknowledge(row.id)}
                                >
                                    Acknowledge
                                </Button>
                            )}
                        </li>
                    ))}
                </ul>
            )}
        </Card>
    );
}
