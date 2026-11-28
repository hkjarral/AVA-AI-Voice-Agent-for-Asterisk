import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import yaml from 'js-yaml';
import { useAuth } from '../auth/AuthContext';
import { Button, Card, Field, PageHeader, Select, TextArea } from '../components/ui';
import TestAgentModal from '../components/agents/TestAgentModal';
import DraftAgentPanel from '../components/assistant/DraftAgentPanel';
import {
    asTestDraft,
    blankDraft,
    proposalDraft,
    reviseChanges,
    type Engine,
} from '../components/assistant/agentDraft';
import {
    binding,
    loadProposal,
    proposalUrl,
    refusal,
    originNotice,
    refusalReason,
    reviewed,
    revisionNumbers,
    type Proposal,
    type ProposalRef,
} from '../components/assistant/proposalReview';
import { isFullAgentProvider } from '../utils/providerNaming';

type Template = { id: string; display_name: string; prompt?: string; greeting?: string; role_label?: string };
type Catalog = { engines: Engine[]; tools: string[]; templates: Template[] };
type Result = { slug: string; revisions: number[] };
const endpoint = '/api/assistant/ask';
function configuredEngines(content: string): Engine[] {
    const cfg = yaml.load(content) as {
        providers?: Record<string, { enabled?: boolean }>;
        pipelines?: Record<string, unknown>;
    } | null;
    const pipelines = Object.keys(cfg?.pipelines || {});
    return [
        ...pipelines.map(name => ({ name, kind: 'pipeline' as const })),
        ...Object.entries(cfg?.providers || {})
            .filter(
                ([n, p]) => p && p.enabled !== false && isFullAgentProvider(p, n) && !pipelines.includes(n)
            )
            .map(([name]) => ({ name, kind: 'provider' as const })),
    ];
}
function CreatedAgent({ result }: { result: Result }) {
    const [dialplan, setDialplan] = useState<string | null>(null);
    useEffect(() => {
        const c = new AbortController();
        axios
            .get('/api/agents/' + encodeURIComponent(result.slug) + '/dialplan', { signal: c.signal })
            .then(({ data }) => {
                if (!c.signal.aborted) setDialplan(typeof data.dialplan === 'string' ? data.dialplan : '');
            })
            .catch(() => {
                if (!c.signal.aborted) setDialplan('');
            });
        return () => c.abort();
    }, [result.slug]);
    return (
        <Card title="Created">
            <div className="space-y-3">
                <Link
                    className="text-primary underline"
                    to={'/agents/' + encodeURIComponent(result.slug) + '/edit'}
                >
                    Open agent editor
                </Link>
                {result.revisions.map(r => (
                    <p key={r}>
                        <Link className="text-primary underline" to={'/changes?rev=' + r}>
                            Revision {r}
                        </Link>
                    </p>
                ))}
                {dialplan ? (
                    <Field label="Dialplan" help="PBX dialplan used to route calls to this agent.">
                        <TextArea readOnly rows={5} value={dialplan} className="font-mono" />
                    </Field>
                ) : (
                    <p role="status">
                        {dialplan === null
                            ? 'Loading dialplan…'
                            : 'Dialplan unavailable. You can copy it from Agents.'}
                    </p>
                )}
            </div>
        </Card>
    );
}
export default function AgentBuildPage() {
    const { isAdmin, capabilities, user } = useAuth();
    return isAdmin && capabilities.includes('config.approve') ? (
        <Builder key={user?.username} />
    ) : (
        <h1>You don&apos;t have access to this page</h1>
    );
}
function Builder() {
    const [available, setAvailable] = useState<boolean | null>(null);
    const [catalog, setCatalog] = useState<Catalog>({ engines: [], tools: [], templates: [] });
    const [catalogError, setCatalogError] = useState('');
    const [description, setDescription] = useState('');
    const [template, setTemplate] = useState('');
    const [draft, setDraft] = useState(blankDraft);
    const [proposal, setProposal] = useState<Proposal | null>(null);
    const [busy, setBusy] = useState<'' | 'asking' | 'editing' | 'creating'>('');
    const [error, setError] = useState('');
    const [stale, setStale] = useState(false);
    const [uncertain, setUncertain] = useState(false);
    const [testing, setTesting] = useState(false);
    const [created, setCreated] = useState<Result | null>(null);
    const [retry, setRetry] = useState(0);
    const lock = useRef(false);
    const mounted = useRef(true);
    const askController = useRef<AbortController | null>(null);
    useEffect(() => {
        mounted.current = true;
        const c = new AbortController();
        const options = { signal: c.signal };
        Promise.all([axios.get('/api/assistant/status', options), axios.get('/api/assistant/gate', options)])
            .then(([s, g]) => {
                if (!c.signal.aborted) setAvailable(s.data.enabled === true && g.data.open === true);
            })
            .catch(() => {
                if (!c.signal.aborted) setAvailable(false);
            });
        setCatalogError('');
        async function metadata() {
            const failures: string[] = [];
            async function read<T>(name: string, readValue: () => Promise<T>, fallback: T) {
                try {
                    return await readValue();
                } catch {
                    failures.push(name);
                    return fallback;
                }
            }
            const [engines, tools, templates] = await Promise.all([
                read(
                    'engines',
                    async () =>
                        configuredEngines((await axios.get('/api/config/yaml', options)).data.content),
                    []
                ),
                read(
                    'tools',
                    async () => {
                        const { data } = await axios.get('/api/tools/catalog', options);
                        if (!Array.isArray(data?.tools)) throw new Error('Invalid tool catalog');
                        return data.tools
                            .filter(
                                (t: { enabled?: boolean; name?: string }) =>
                                    t.enabled !== false && typeof t.name === 'string'
                            )
                            .map((t: { name: string }) => t.name) as string[];
                    },
                    []
                ),
                read(
                    'templates',
                    async () => {
                        const { data } = await axios.get('/api/agents/templates', options);
                        if (!Array.isArray(data)) throw new Error('Invalid templates');
                        return data as Template[];
                    },
                    []
                ),
            ]);
            if (!c.signal.aborted) {
                setCatalog({ engines, tools, templates });
                setCatalogError(failures.join(', '));
            }
        }
        void metadata();
        return () => {
            mounted.current = false;
            c.abort();
            askController.current?.abort();
        };
    }, [retry]);
    const dirty = proposal && JSON.stringify(draft) !== JSON.stringify(proposalDraft(proposal));
    const complete = !!draft.display_name.trim() && catalog.engines.some(e => e.name === draft.engine);
    function release() {
        lock.current = false;
        if (mounted.current) setBusy('');
    }
    function conflict(e: unknown) {
        const state = refusal(e);
        if (state) {
            setStale(true);
            setError(
                state === 'expired'
                    ? 'This draft expired before it was approved.'
                    : originNotice(refusalReason(e)) ?? 'Your configuration changed since this draft was made.'
            );
        } else setError('The draft could not be saved. Your edits are still here.');
    }
    async function describe() {
        if (!available || !description.trim() || lock.current) return;
        const c = new AbortController();
        askController.current = c;
        lock.current = true;
        setBusy('asking');
        setError('');
        try {
            const { data } = await axios.post(
                endpoint,
                { question: 'Draft a new agent from this description:\n' + description.trim() },
                { signal: c.signal }
            );
            const refs: ProposalRef[] = Array.isArray(data.proposals) ? data.proposals.slice(0, 3) : [];
            const proposals = await Promise.all(refs.map(ref => loadProposal(ref, c.signal)));
            const candidate = proposals.find(p => p.kind === 'agent_create' && p.state === 'pending');
            if (!candidate) throw new Error('Missing draft');
            const next = proposalDraft(candidate);
            if (!c.signal.aborted) {
                setProposal(candidate);
                setDraft(next);
                setStale(false);
                setTemplate('');
            }
        } catch {
            if (!c.signal.aborted)
                setError('A verified agent draft was unavailable. Try again or start from a template.');
        } finally {
            release();
        }
    }
    async function revise() {
        if (!proposal || !dirty || !complete || lock.current || stale) return;
        lock.current = true;
        setBusy('editing');
        setError('');
        try {
            const { data } = await axios.patch(proposalUrl(proposal.id), {
                ...binding(proposal),
                ...reviseChanges(proposal, draft, catalog.engines),
            });
            if (data.id !== proposal.id || data.version !== proposal.version + 1 || data.state !== 'pending')
                throw new Error('Unexpected revision');
            const next = reviewed(data, data);
            const nextDraft = proposalDraft(next);
            if (mounted.current) {
                setProposal(next);
                setDraft(nextDraft);
            }
        } catch (e) {
            if (mounted.current) conflict(e);
        } finally {
            release();
        }
    }
    async function create() {
        if (!complete || lock.current || dirty || stale || uncertain) return;
        lock.current = true;
        setBusy('creating');
        setError('');
        try {
            const pipeline = catalog.engines.some(e => e.name === draft.engine && e.kind === 'pipeline');
            const { data } = proposal
                ? await axios.post(proposalUrl(proposal.id) + '/approve', binding(proposal))
                : await axios.post('/api/agents', {
                      display_name: draft.display_name.trim(),
                      provider: pipeline ? '' : draft.engine,
                      prompt: draft.prompt,
                      greeting: draft.greeting,
                      voice: draft.voice || null,
                      ...asTestDraft(draft).advanced,
                      tools_json: draft.tools.length ? JSON.stringify(draft.tools) : null,
                      extra_json: pipeline ? JSON.stringify({ pipeline: draft.engine }) : null,
                  });
            const slug = data.agent_slug || data.slug || proposal?.target.replace(/^agent:/, '');
            if (typeof slug !== 'string' || !/^[A-Za-z0-9_-]+$/.test(slug))
                throw new Error('No safe created ID');
            if (mounted.current) setCreated({ slug, revisions: revisionNumbers(data) });
        } catch (e) {
            if (!mounted.current) return;
            if (proposal && refusal(e)) conflict(e);
            else if ((e as { response?: { status: number } }).response?.status === 422)
                setError('Review the agent settings before creating.');
            else {
                setUncertain(true);
                setError(
                    'Creation could not be confirmed. Check Agents and Change History before creating another agent.'
                );
            }
        } finally {
            release();
        }
    }
    function choose(value: string) {
        setTemplate(value);
        const t = catalog.templates.find(t => t.id === value);
        const d = blankDraft();
        if (t) {
            d.display_name = t.display_name;
            d.prompt = t.prompt || '';
            d.greeting = t.greeting || '';
            d.advanced.role_label = t.role_label || '';
        }
        setDraft(d);
        setProposal(null);
        setStale(false);
        setError('');
    }
    return (
        <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
            <PageHeader
                title="Describe an agent"
                description="Review the draft, test it by typing, then create your agent."
            />
            {created ? (
                <CreatedAgent result={created} />
            ) : (
                <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                    <Card title="Start a draft">
                        <div className="space-y-4">
                            {available === null ? (
                                <p role="status">Checking assistant availability…</p>
                            ) : available ? (
                                <form
                                    className="space-y-3"
                                    onSubmit={e => {
                                        e.preventDefault();
                                        void describe();
                                    }}
                                >
                                    <Field label="Describe your agent" help="Describe the agent’s purpose, caller flow, and permitted actions.">
                                        <TextArea
                                            rows={5}
                                            maxLength={3800}
                                            value={description}
                                            placeholder="What should your agent say and do?"
                                            onChange={e => setDescription(e.target.value)}
                                        />
                                    </Field>
                                    <Button
                                        type="submit"
                                        disabled={!description.trim() || !!busy || uncertain}
                                    >
                                        {busy === 'asking' ? 'Drafting…' : 'Draft agent'}
                                    </Button>
                                </form>
                            ) : (
                                <p className="text-sm">
                                    To enable descriptions, choose an assistant provider and pass its model
                                    check in{' '}
                                    <Link className="text-primary underline" to="/providers">
                                        Providers
                                    </Link>
                                    . You can still build and test a draft here.
                                </p>
                            )}
                            <Field label="Template" help="Start from one of the available agent templates.">
                                <Select
                                    value={template}
                                    disabled={!!busy || uncertain}
                                    onChange={e => choose(e.target.value)}
                                >
                                    <option value="">Blank agent</option>
                                    {catalog.templates.map(t => (
                                        <option key={t.id} value={t.id}>
                                            {t.display_name}
                                        </option>
                                    ))}
                                </Select>
                            </Field>
                            {catalogError && (
                                <p role="alert">
                                    Could not load {catalogError}.{' '}
                                    <Button variant="secondary" onClick={() => setRetry(r => r + 1)}>
                                        Retry
                                    </Button>
                                </p>
                            )}
                            {error && <p role="alert">{error}</p>}
                            {stale && (
                                <Button disabled={!!busy || !available} onClick={() => void describe()}>
                                    Redraft
                                </Button>
                            )}
                            {uncertain && (
                                <Link to="/agents" className="text-primary underline">
                                    Check Agents
                                </Link>
                            )}
                        </div>
                    </Card>
                    <DraftAgentPanel
                        draft={draft}
                        proposal={proposal}
                        engines={catalog.engines}
                        tools={catalog.tools}
                        disabled={!!busy || stale || uncertain}
                        onChange={setDraft}
                        onBlur={() => void revise()}
                    >
                        {dirty && !stale && (
                            <Button
                                variant="secondary"
                                disabled={!!busy || !complete}
                                onClick={() => void revise()}
                            >
                                Save draft edits
                            </Button>
                        )}
                        <Button
                            variant="secondary"
                            disabled={!complete || !!busy}
                            onClick={() => setTesting(true)}
                        >
                            Talk to it
                        </Button>
                        <Button
                            disabled={!complete || !!busy || !!dirty || stale || uncertain}
                            onClick={() => void create()}
                        >
                            {busy === 'creating' ? 'Creating…' : 'Create agent'}
                        </Button>
                        {busy === 'editing' && <span role="status">Saving draft…</span>}
                    </DraftAgentPanel>
                </div>
            )}
            {testing && (
                <TestAgentModal subject={{ draft: asTestDraft(draft) }} onClose={() => setTesting(false)} />
            )}
        </div>
    );
}
