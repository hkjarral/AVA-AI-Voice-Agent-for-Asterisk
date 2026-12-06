import LLMPage from './Advanced/LLMPage';
import type { Agent } from '../components/agents/AgentForm';

export default function AgentDefaults({ agents }: { agents: Agent[] }) {
    return <LLMPage scope="defaults" agentCount={agents.length} />;
}
