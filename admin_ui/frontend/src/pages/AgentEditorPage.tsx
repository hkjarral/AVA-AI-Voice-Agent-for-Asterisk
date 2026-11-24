import SavedAgentActions from '../components/agents/SavedAgentActions';
import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import axios from 'axios';
import AgentForm, { type Agent } from '../components/agents/AgentForm';
import type { SaveResult } from '../hooks/useSettingsForm';

export default function AgentEditorPage() {
    const { slug } = useParams();
    const [search] = useSearchParams();
    const navigate = useNavigate();
    const location = useLocation();
    const [receipt,setReceipt] = useState<SaveResult | undefined>();
    const [generation,setGeneration] = useState(0);
    const [agent, setAgent] = useState<Agent | null>(null);
    const [loading, setLoading] = useState(!!slug);
    const [error, setError] = useState('');
    useEffect(() => {
        const controller = new AbortController();
        setError(''); setLoading(!!slug); setAgent(null); setReceipt(location.state?.agentSave);
        if (slug) axios.get<Agent>(`/api/agents/${encodeURIComponent(slug)}`, { signal: controller.signal })
            .then(result => setAgent(result.data))
            .catch(error => { if (!controller.signal.aborted) setError(error.response?.status === 404 ? 'This agent no longer exists.' : 'Could not load this agent. Please try again.'); })
            .finally(() => { if (!controller.signal.aborted) setLoading(false); });
        return () => controller.abort();
    }, [slug]);
    if (loading) return <p role="status" className="p-8 text-muted-foreground">Loading agent settings…</p>;
    if (error) return <div role="alert" className="space-y-4 p-6"><p>{error}</p><Link to="/agents" className="text-primary underline">Back to agents</Link></div>;
    const requested = search.get('section');
    const section = requested && ['general', 'conversation', 'tools', 'advanced'].includes(requested) ? requested : 'general';
    return <AgentForm key={`${slug || 'new'}-${generation}`} isOpen agent={agent} initialSection={section}
        actions={agent && agent.slug===slug && <SavedAgentActions key={agent.slug} agent={agent}/>}
        onClose={() => navigate('/agents')} savedResult={receipt}
        onSaved={(updated,result)=>{
            if (!slug && updated?.slug) {
                navigate(`/agents/${encodeURIComponent(updated.slug)}/edit`, {replace:true,state:{agentSave:result}});
            } else if (updated?.display_name) {
                setAgent(updated);setReceipt(result);setGeneration(value=>value+1);
            }
        }} />;
}
