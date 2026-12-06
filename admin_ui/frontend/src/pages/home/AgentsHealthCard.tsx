import { Button, Card, Pill } from '../../components/ui';
import type { Agent } from './types';

export function AgentsHealthCard({
    agents,
    next,
    previous,
}: {
    agents: Agent[];
    next?: () => void;
    previous?: () => void;
}) {
    return (
        <Card title="Agent health" description="Last five calls per active agent">
            {agents.length === 0 && (
                <p className="text-sm text-muted-foreground">No active agents.</p>
            )}
            <ul className="divide-y">
                {agents.map(a => (
                    <li
                        className="flex flex-wrap items-center justify-between gap-2 py-2"
                        key={a.slug}
                    >
                        <strong className="text-sm">{a.slug}</strong>
                        {!a.calls ? (
                            <span className="text-sm text-muted-foreground">No calls yet</span>
                        ) : (
                            <div
                                className="flex flex-wrap gap-1"
                                aria-label="Outcomes, newest first"
                            >
                                {a.outcomes.map((outcome, index) => (
                                    <Pill
                                        key={index}
                                        tone={
                                            outcome === 'ok'
                                                ? 'success'
                                                : outcome === 'failed'
                                                  ? 'danger'
                                                  : 'neutral'
                                        }
                                    >
                                        {outcome}
                                    </Pill>
                                ))}
                            </div>
                        )}
                    </li>
                ))}
            </ul>
            {(previous || next) && (
                <div className="mt-2 flex gap-2">
                    {previous && (
                        <Button size="sm" variant="secondary" onClick={previous}>
                            Previous agents
                        </Button>
                    )}
                    {next && (
                        <Button size="sm" variant="secondary" onClick={next}>
                            Next agents
                        </Button>
                    )}
                </div>
            )}
        </Card>
    );
}
