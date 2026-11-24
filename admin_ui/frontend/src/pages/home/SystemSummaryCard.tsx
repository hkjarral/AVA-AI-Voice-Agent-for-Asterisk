import { Link } from 'react-router-dom';
import { Card, Pill } from '../../components/ui';
import type { Health } from './types';

export function SystemSummaryCard({ health }: { health: Health }) {
    return (
        <Card
            title="System"
            actions={
                <Link className="text-sm text-brand-text underline" to="/?view=topology">
                    Live System Topology
                </Link>
            }
        >
            <ul className="flex flex-wrap gap-2">
                {health.components.map(c => (
                    <li key={c.name}>
                        <Pill
                            tone={
                                c.state === 'ready' || c.state === 'healthy'
                                    ? 'success'
                                    : c.state === 'error'
                                      ? 'danger'
                                      : 'neutral'
                            }
                        >
                            {c.name} · {c.state}
                        </Pill>
                    </li>
                ))}
            </ul>
            {health.components.length === 0 && (
                <p className="text-sm text-muted-foreground">No health observations yet.</p>
            )}
        </Card>
    );
}
