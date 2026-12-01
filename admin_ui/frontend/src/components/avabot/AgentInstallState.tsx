import { Button } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import HostNetworkCause from './HostNetworkCause';
import type { AgentSummary } from '../../api/avaBotOnboarding';

const LABELS: Record<string, string> = {online: 'online', installing: 'installing', offline: 'offline', not_installed: 'not installed'};

/** "Agent: online", or null when this deployment has no agent (or the build predates it). */
export const agentLabel = (agent?: AgentSummary | null) =>
    !agent || agent.status === 'unavailable' ? null : agent.lane === 'off' ? 'Agent lane: off' : `Agent: ${LABELS[agent.status] ?? agent.status.replace(/_/g, ' ')}`;

/** True when Retry optional installation would start the agent. */
export const agentNeedsRetry = (agent?: AgentSummary | null) =>
    !!agent && agent.lane !== 'off' && agent.status !== 'installing' && agent.status !== 'online' && agent.status !== 'unavailable'
    && agent.install_error !== 'disabled';

/** The agent's state line, its install outcome with the detected cause, and the shared retry. */
export default function AgentInstallState({agent, onRetry, retrying, onFixed, compact = false}: {
    agent?: AgentSummary | null; onRetry?: () => void; retrying?: boolean; onFixed?: () => void; compact?: boolean;
}) {
    const label = agentLabel(agent);
    if (!agent || !label) return null;
    const failed = agent.lane !== 'off' && agent.install_error === 'failed';
    return <div className="mt-2 text-xs" data-agent-state={agent.status}>
        <p className="flex items-center gap-1">{label}
            <HelpTooltip ariaLabel="About the AVA agent" content="The agent lane runs inside AVA Bot and reports separately from channels. Tools controls chat routing, not module readiness. Until the lane is available, AVA answers chat itself. Voice calls never depend on it."/>
        </p>
        {!compact && failed && <div role="alert" className="mt-1 text-danger">
            <p>AVA Bot is on; the assistant upgrade did not install. AVA answers chat itself meanwhile.</p>
            {agent.install_error_detail && <p>{agent.install_error_detail}</p>}
        </div>}
        {!compact && agent.install_error === 'disabled' && <p className="mt-1 text-muted-foreground">The assistant upgrade is turned off on this server (AVA_AGENT_ENABLED).</p>}
        {!compact && agent.lane !== 'off' && (failed || agent.status === 'offline') && <HostNetworkCause profile="ava-agent" onFixed={onFixed}/>}
        {onRetry && failed && <Button className="mt-1" size="sm" variant="secondary" disabled={retrying} onClick={onRetry}>Retry optional installation</Button>}
    </div>;
}
