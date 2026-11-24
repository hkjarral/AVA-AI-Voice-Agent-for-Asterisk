import { Button, Card, Pill } from '../../components/ui';
import type { Health } from './types';
import { useSystemRecovery } from '../../hooks/useSystemRecovery';

interface Props {
    health?: Health;
    failed: boolean;
    isAdmin: boolean;
    onRecovered: () => void;
}

export function SystemSummaryCard({ health, failed, isAdmin, onRecovered }: Props) {
    const recovery = useSystemRecovery({onReconnect: onRecovered, onDirectoriesFixed: onRecovered});
    return (
        <Card title="System">
            {failed && <div className="mb-2 space-y-2 text-sm">
                <p>System health could not be refreshed.</p>
                {isAdmin && <>
                    <p className="text-muted-foreground">Reconnect ARI restarts the AI Engine after checking for active calls. Fix directories repairs audio storage.</p>
                    <div className="flex flex-wrap gap-2">
                        <Button variant="secondary" loading={recovery.reconnectingAri} onClick={recovery.handleReconnectAri}>Reconnect ARI</Button>
                        <Button variant="secondary" loading={recovery.fixingDirectories} onClick={recovery.handleFixDirectories}>Fix directories</Button>
                    </div>
                </>}
            </div>}
            <ul className="flex flex-wrap gap-2">
                {health?.components.map(c => (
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
            {health?.components.length === 0 && (
                <p className="text-sm text-muted-foreground">No health observations yet.</p>
            )}
        </Card>
    );
}
