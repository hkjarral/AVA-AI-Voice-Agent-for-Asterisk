import { useEffect, useState } from 'react';
import axios from 'axios';
import { Button, Field, Select, TextInput } from '../ui';
import { api, detail } from './model';

type Hit = {
    text: string;
    source: string;
    note: string;
    section: string;
    effective: string | null;
    score: number;
    linked_from?: string;
};
type Result = {
    status: string;
    reason?: string;
    passages: Hit[];
    considered: { hit: Hit; reason: string; passed: boolean }[];
    match_threshold: number;
    companion_floor: number;
};
export function QuestionInspector({ folders }: { folders: string[] }) {
    const [question, setQuestion] = useState('');
    const [agent, setAgent] = useState('');
    const [scope, setScope] = useState<string[] | null>(null);
    const [agents, setAgents] = useState<{ slug: string; display_name: string }[]>([]);
    const [agentError, setAgentError] = useState(false);
    const [result, setResult] = useState<Result | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    useEffect(() => {
        let mounted = true;
        axios
            .get('/api/agents')
            .then(r => {
                if (mounted) setAgents(r.data);
            })
            .catch(() => {
                if (mounted) setAgentError(true);
            });
        return () => {
            mounted = false;
        };
    }, []);
    const selected = scope?.filter(f => folders.includes(f)) ?? folders;
    async function inspect() {
        setBusy(true);
        setResult(null);
        setError('');
        try {
            const { data } = await axios.post<Result>(api + '/test-question', {
                question: question.trim(),
                ...(agent ? { agent } : { folders: selected }),
            });
            setResult(data);
        } catch (e) {
            setError(detail(e, 'Could not test this question.'));
        } finally {
            setBusy(false);
        }
    }
    return (
        <section aria-label="Test a question" className="space-y-4 rounded-xl border border-border p-4">
            <h2 className="text-lg font-semibold">Test a question</h2>
            <p className="text-sm text-muted-foreground">
                OpenAI was the only provider measured. It found the right passage for 87 of 99 answerable questions
                (88%, below the 90% target) and stated an unsupported fact on 0 of 23 questions the notes could not answer.
                If a question misses, add the caller’s wording to the note’s aliases and test again.
            </p>
            <Field label="Question">
                <TextInput maxLength={2000} value={question} onChange={e => setQuestion(e.target.value)} />
            </Field>
            <Field label="Search as">
                <Select value={agent} onChange={e => setAgent(e.target.value)}>
                    <option value="">Selected folders</option>
                    {agents.map(a => (
                        <option key={a.slug} value={a.slug}>
                            {a.display_name}
                        </option>
                    ))}
                </Select>
            </Field>
            {agentError && <p role="status">Agent list unavailable. You can still test folders.</p>}
            {!agent && (
                <Field label="Folders">
                    <Select
                        multiple
                        value={selected}
                        onChange={e => setScope(Array.from(e.target.selectedOptions, o => o.value))}
                    >
                        {folders.map(f => (
                            <option key={f}>{f}</option>
                        ))}
                    </Select>
                </Field>
            )}
            <Button
                loading={busy}
                disabled={!question.trim() || (!agent && !selected.length)}
                onClick={inspect}
            >
                Test question
            </Button>
            {error && <p role="alert">{error}</p>}
            {result?.status === 'inactive' && (
                <div role="status">
                    <strong>Knowledge is not active for this Agent.</strong>
                    <p>{({
                        hosted_prompt_required: 'Open the Agent in AVA and follow the ElevenLabs Knowledge setup steps to add a local prompt and connect the search tool.',
                        no_folders: 'Assign at least one knowledge folder to the Agent.',
                        missing_folders: 'The assigned folders are unavailable. Review the Agent’s Knowledge settings.',
                        invalid_grant: 'Review the folder configuration in the Agent’s Knowledge settings.',
                    } as Record<string, string>)[result.reason ?? ''] || 'Review the Agent’s Knowledge settings.'}</p>
                </div>
            )}
            {result && result.status !== 'inactive' && (
                <div aria-live="polite" className="space-y-3">
                    <p>
                        At least one passage must score {result.match_threshold} to match. Companion passages
                        need {result.companion_floor} or an explicit note link.
                    </p>
                    {result.status === 'unavailable' ? (
                        <p>AVA cannot search the notes right now. Ask an administrator to choose Rebuild index on the Knowledge page, then test the question again.</p>
                    ) : !result.passages.length ? (
                        <div>
                            <p>No matching passages.</p>
                            <p>Try two to five key words. If a relevant note uses different terms, add the words callers use to the note’s aliases.</p>
                        </div>
                    ) : (
                        <ol className="space-y-3">
                            {result.passages.map((h, i) => (
                                <li key={i} className="rounded-lg bg-muted/40 p-3">
                                    <strong>{h.source}</strong> · {h.section} · {h.effective || 'Undated'} ·
                                    Score {h.score.toFixed(3)}
                                    <p className="text-xs break-words">
                                        {h.note}
                                        {h.linked_from && ' · Linked from ' + h.linked_from}
                                    </p>
                                    <p className="whitespace-pre-wrap break-words">{h.text}</p>
                                </li>
                            ))}
                        </ol>
                    )}
                    {result.considered.some(c => !['selected', 'linked'].includes(c.reason)) && (
                        <details>
                            <summary>Skipped passages</summary>
                            <ul>
                                {result.considered
                                    .filter(c => !['selected', 'linked'].includes(c.reason))
                                    .map((c, i) => (
                                        <li key={i}>
                                            {c.hit.source} · {c.hit.section} · {c.hit.score.toFixed(3)} ·{' '}
                                            {c.reason.replace(/_/g, ' ')}
                                        </li>
                                    ))}
                            </ul>
                        </details>
                    )}
                </div>
            )}
        </section>
    );
}
