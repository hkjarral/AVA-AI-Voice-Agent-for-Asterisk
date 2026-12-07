import ReactMarkdown from 'react-markdown';
import handsetSteps from '../../content/pbx-handset-check.md?raw';
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Button, Field, Select, Toggle } from '../ui';

type Agent = {
    slug: string;
    display_name: string;
    is_active: boolean | number;
    is_default: boolean | number;
};
type Observation = { status: string; detail: string };
type Result = {
    test_run_id: string;
    finished: boolean;
    route_reached: Observation;
    test_audio_exchanged: Observation;
    cleanup: Observation;
};
type Confirmation = { confirmed_by: string; confirmed_at: string };

function Evidence({ label, observation }: { label: string; observation?: Observation }) {
    return (
        <div>
            <dt className="font-medium">{label}</dt>
            <dd>
                {observation ? (
                    <>
                        <span>{observation.status}</span>
                        <p>{observation.detail}</p>
                    </>
                ) : (
                    'Not tested'
                )}
            </dd>
        </div>
    );
}

function AgentTestResults({ agent }: { agent: string }) {
    const [testId, setTestId] = useState<string | null>(null);
    const [result, setResult] = useState<Result | null>(null);
    const [pollAttempt, setPollAttempt] = useState(0);
    const [pollError, setPollError] = useState(false);
    const [checked, setChecked] = useState(false);
    const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
    const [confirmationAvailable, setConfirmationAvailable] = useState(false);
    const [confirmationAttempt, setConfirmationAttempt] = useState(0);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const inFlight = useRef(false);
    const active = useRef(false);
    useEffect(() => {
        active.current = true;
        return () => {
            active.current = false;
        };
    }, []);
    useEffect(() => {
        let current = true;
        setConfirmationAvailable(false);
        axios
            .get('/api/pbx/audio-confirmation', { params: { agent } })
            .then(({ data }) => {
                if (!data || !('confirmation' in data)) throw Error();
                if (current) {
                    setConfirmation(data.confirmation);
                    setConfirmationAvailable(true);
                }
            })
            .catch(() => {
                if (current) setError('The saved audio confirmation could not be read.');
            });
        return () => {
            current = false;
        };
    }, [agent, confirmationAttempt]);

    useEffect(() => {
        if (!testId) return;
        let current = true;
        let timer: ReturnType<typeof setTimeout>;
        async function poll() {
            try {
                const { data } = await axios.get<Result>('/api/pbx/selftest/' + testId);
                if (!current) return;
                if (data?.test_run_id !== testId || typeof data.finished !== 'boolean')
                    throw Error();
                setResult(data);
                if (!data.finished) timer = setTimeout(poll, 1250);
            } catch {
                if (current) setPollError(true);
            }
        }
        void poll();
        return () => {
            current = false;
            clearTimeout(timer);
        };
    }, [testId, pollAttempt]);
    async function action(kind: 'test' | 'confirm') {
        if (inFlight.current) return;
        inFlight.current = true;
        setBusy(true);
        setError('');
        try {
            if (kind === 'test') {
                const { data } = await axios.post('/api/pbx/selftest', { agent });
                if (!data?.test_run_id) throw Error();
                if (active.current) {
                    setResult(null);
                    setPollError(false);
                    setTestId(data.test_run_id);
                }
            } else {
                const { data } = await axios.post('/api/pbx/confirm-audio', {
                    agent,
                    consent: true,
                });
                if (!data?.confirmation) throw Error();
                if (active.current) {
                    setConfirmation(data.confirmation);
                    setChecked(false);
                }
            }
        } catch {
            if (active.current)
                setError(
                    kind === 'test'
                        ? 'The test request could not be verified.'
                        : 'The audio confirmation could not be verified.'
                );
        } finally {
            inFlight.current = false;
            if (active.current) setBusy(false);
        }
    }
    return (
        <>
            <Button
                variant="secondary"
                disabled={busy || Boolean(testId && !result?.finished)}
                onClick={() => void action('test')}
            >
                Run agent test
            </Button>
            {pollError && (
                <p role="alert">
                    The test result could not be read.{' '}
                    <Button
                        variant="ghost"
                        onClick={() => {
                            setPollError(false);
                            setPollAttempt(n => n + 1);
                        }}
                    >
                        Check this test again
                    </Button>
                </p>
            )}
            {testId && !result?.finished && !pollError && (
                <p role="status">Waiting for the test route and media observations…</p>
            )}
            <dl className="space-y-2 text-sm" aria-live="polite">
                <Evidence label="Route reached" observation={result?.route_reached} />
                <Evidence label="Test audio exchanged" observation={result?.test_audio_exchanged} />
                <div>
                    <dt className="font-medium">A person confirmed two-way audio</dt>
                    <dd>
                        {!confirmationAvailable
                            ? 'Confirmation unavailable'
                            : confirmation
                              ? confirmation.confirmed_by + ' · ' + confirmation.confirmed_at
                              : 'No confirmation recorded'}
                    </dd>
                </div>
                {result?.cleanup && <Evidence label="Test cleanup" observation={result.cleanup} />}
            </dl>
            <p className="text-sm text-muted-foreground">
                These checks do not test an outside trunk.
            </p>
            <Field
                label="I heard audio in both directions on a real call"
                help="Only record this after speaking and listening on a real call with this Agent."
            >
                <Toggle
                    role="checkbox"
                    checked={checked}
                    disabled={!confirmationAvailable || busy}
                    onChange={e => setChecked(e.target.checked)}
                />
            </Field>
            <Button
                variant="secondary"
                disabled={!checked || !confirmationAvailable || busy}
                onClick={() => void action('confirm')}
            >
                Save audio confirmation
            </Button>
            {error && <p role="alert">{error}</p>}
            {!confirmationAvailable && error && (
                <Button
                    variant="ghost"
                    onClick={() => {
                        setError('');
                        setConfirmationAttempt(n => n + 1);
                    }}
                >
                    Reload confirmation
                </Button>
            )}
        </>
    );
}

export function AgentRouteTest() {
    const [agents, setAgents] = useState<Agent[] | null>(null);
    const [selected, setSelected] = useState('');
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        let current = true;
        axios
            .get<Agent[]>('/api/agents')
            .then(({ data }) => {
                if (!Array.isArray(data)) throw Error();
                const active = data.filter(a => a.is_active);
                if (current) {
                    setAgents(active);
                    setSelected((active.find(a => a.is_default) ?? active[0])?.slug ?? '');
                }
            })
            .catch(() => {
                if (current) setFailed(true);
            });
        return () => {
            current = false;
        };
    }, [attempt]);
    return (
        <section
            className="space-y-3 rounded-lg border bg-card p-4"
            aria-label="Test an Agent route"
        >
            <h2 className="text-lg font-semibold">Test an Agent route</h2>
            <details className="prose prose-sm max-w-none">
                <summary>How to check both directions with a phone</summary>
                <ReactMarkdown>{handsetSteps}</ReactMarkdown>
            </details>
            {failed ? (
                <p role="alert">
                    Active Agents could not be loaded.{' '}
                    <Button
                        variant="ghost"
                        onClick={() => {
                            setFailed(false);
                            setAttempt(n => n + 1);
                        }}
                    >
                        Retry Agent list
                    </Button>
                </p>
            ) : !agents ? (
                <p role="status">Loading active Agents…</p>
            ) : agents.length === 0 ? (
                <p>Activate an Agent to test its route.</p>
            ) : (
                <>
                    <Field
                        label="Agent to test"
                        help="The test uses the saved route for this active Agent."
                    >
                        <Select value={selected} onChange={e => setSelected(e.target.value)}>
                            {agents.map(a => (
                                <option key={a.slug} value={a.slug}>
                                    {a.display_name}
                                </option>
                            ))}
                        </Select>
                    </Field>
                    {selected && <AgentTestResults key={selected} agent={selected} />}
                </>
            )}
        </section>
    );
}
