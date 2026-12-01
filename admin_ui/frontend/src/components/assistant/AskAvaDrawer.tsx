import HelpTooltip from '../ui/HelpTooltip';
import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import ProposalCard from './ProposalCard';
import LightMarkup from './LightMarkup';
import {validRef,type ProposalRef} from './proposalReview';
import { Modal } from '../ui/Modal';
import {TextArea} from '../ui/TextArea';

type Answer = {
    proposals?: ProposalRef[];
    review_available?: boolean;
    text: string;
    stages?: { name: string; status: string }[];
    commentary?: string | null;
    disclosure?: string;
    evidence: string[];
    not_observed: string[];
    model: { provider: string; model: string } | null;
};
const eventName = 'ava:ask';
type AskRequest = string | {question: string; submit?: boolean};
export function openAskAva(request?: AskRequest) {
    window.dispatchEvent(new CustomEvent(eventName, { detail: request }));
}

export default function AskAvaDrawer({canApprove=false}:{canApprove?:boolean}) {
    const [enabled, setEnabled] = useState<boolean | 'error' | 'split-host' | null>(null);
    const [statusRequest, setStatusRequest] = useState(0);
    const [open, setOpen] = useState(false);
    const [callId, setCallId] = useState<string>();
    const [question, setQuestion] = useState('');
    const [answer, setAnswer] = useState<Answer | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const request = useRef<AbortController | null>(null);
    const status = useRef<AbortController | null>(null);
    const pendingPrompt = useRef<string | null>(null);
    const composerInput = useRef<HTMLTextAreaElement>(null);
    useEffect(() => {
        if (open && !callId) composerInput.current?.focus();
    }, [open,callId]);

    const submit = useCallback(async (prompt: string, id?: string, review = false) => {
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        setBusy(true);
        setError(null);
        setAnswer(null);
        try {
            const { data } = await axios.post<Answer>(
                '/api/assistant/ask',
                {
                    question: prompt.trim(),
                    ...(id ? { call_id: id } : {}),
                    ...(review ? {intent: "review_setting"} : {}),
                },
                { signal: controller.signal }
            );
            if (!controller.signal.aborted) setAnswer(data);
        } catch (failure) {
            if (!controller.signal.aborted) setError(axios.isAxiosError(failure) && failure.response?.status === 429
                ? 'Ask AVA is at its request limit. Try again later.' : 'Could not get an answer. Try again.');
        } finally {
            if (!controller.signal.aborted) setBusy(false);
        }
    }, []);

    useEffect(() => {
        function show(event: Event) {
            const detail = (event as CustomEvent<AskRequest | null>).detail;
            const id = typeof detail === 'string' ? detail : undefined;
            const prompt = detail && typeof detail === 'object' ? detail.question.trim().slice(0, 4000) : '';
            request.current?.abort();
            status.current?.abort();
            pendingPrompt.current = prompt && typeof detail === 'object' && detail?.submit ? prompt : null;
            setCallId(id);
            setQuestion(prompt);
            setAnswer(null);
            setError(null);
            setBusy(false);
            setStatusRequest(n => n + 1);
            setEnabled(null);
            setOpen(true);
            if (id) void submit('Explain this call', id);
        }
        window.addEventListener(eventName, show);
        return () => {
            window.removeEventListener(eventName, show);
            request.current?.abort();
        };
    }, [submit]);

    useEffect(() => {
        if (!open) return;
        const controller = new AbortController();
        status.current = controller;
        setEnabled(null);
        axios.get<{enabled:boolean;model_unavailable?:string}>('/api/assistant/status', {signal:controller.signal}).then(({data}) => {
            if (controller.signal.aborted) return;
            const prompt = pendingPrompt.current;
            pendingPrompt.current = null;
            if (data.model_unavailable === 'loopback_required') {
                setEnabled('split-host');
                return;
            }
            setEnabled(data.enabled === true);
            if (data.enabled === true && prompt) void submit(prompt);
        }).catch(() => {
            if (!controller.signal.aborted) {
                pendingPrompt.current = null;
                setEnabled('error');
            }
        });
        return () => controller.abort();
    }, [open, statusRequest, submit]);

    const composer = (
        <form
            className="w-full space-y-2"
            onSubmit={event => {
                event.preventDefault();
                if (question.trim() && !busy && enabled === true) void submit(question, callId);
            }}
        >
            <div className="space-y-2">
            <div  className="flex items-center gap-1"><label htmlFor="ask-ava-question" className="block text-sm font-medium">
                Question
            </label><HelpTooltip ariaLabel="Help for this setting" content="Ask AVA a question about the selected call or current settings."/></div>
            <TextArea
                ref={composerInput}
                id="ask-ava-question"
                className="w-full rounded border bg-background p-2"
                value={question}
                maxLength={4000}
                placeholder="Ask about calls, agents or settings"
                rows={2}
                onChange={event => { pendingPrompt.current = null; setQuestion(event.target.value); }}
            />
            </div>
            <button
                disabled={enabled !== true || busy || !question.trim()}
                className="rounded bg-primary px-4 py-2 text-primary-foreground disabled:opacity-50"
            >
                Send
            </button>
        </form>
    );
    return (
        <Modal
            isOpen={open}
            title="Ask AVA"
            drawer
            footer={composer}
            onClose={() => {
                request.current?.abort();
                status.current?.abort();
                pendingPrompt.current = null;
                setOpen(false);
            }}
        >
            {callId && <p className="mb-4 break-all font-mono text-sm text-muted-foreground">Call {callId}</p>}

            {enabled === 'split-host' && <p role="status">Ask AVA model answers require Admin and engine on the same host with a loopback engine URL. Call evidence remains available in Call History.</p>}
            {enabled === false && <p className="my-4">Ask AVA is off. An administrator can enable it and choose a text provider on the Providers page.</p>}
            {enabled === 'error' && <div role="status">Assistant settings are unavailable. <button type="button"
                onClick={() => setStatusRequest(n => n + 1)}>Retry status</button></div>}
            {enabled === true && !callId && !answer && !busy && !error && (
                <div className="flex flex-wrap gap-2">
                    {['Why did the last call fail?', 'Which provider was slowest?'].map(prompt => (
                        <button
                            key={prompt}
                            type="button"
                            className="rounded border px-3 py-2 text-sm hover:bg-accent"
                            onClick={() => void submit(prompt)}
                        >
                            {prompt}
                        </button>
                    ))}
                </div>
            )}
            {busy && (
                <p role="status" className="my-4">
                    Looking up evidence…
                </p>
            )}
            {error && (
                <p role="alert" className="my-4">
                    {error}
                </p>
            )}
            {answer && (
                <section aria-label="Answer" aria-live="polite" className="mt-6 space-y-4 border-t pt-4">
                    {callId && <h3 className="font-semibold">Recorded finding</h3>}
                    <LightMarkup text={answer.text} />
                    {callId && !!answer.stages?.length && <ol className="list-inside list-decimal text-sm">
                        {answer.stages.map(stage => <li key={stage.name}>{stage.name.replace(/_/g, ' ')} — {stage.status.replace(/_/g, ' ')}</li>)}
                    </ol>}
                    {answer.commentary && <section><h3 className="font-semibold">Model commentary</h3>
                        <p className="whitespace-pre-wrap">{answer.commentary}</p></section>}
                    <p className="text-sm text-muted-foreground">
                        {answer.disclosure || (answer.model
                            ? answer.model.provider + ' · ' + answer.model.model
                            : 'Model use was not reported.')}
                    </p>
                    {[
                        ['Evidence', answer.evidence],
                        ['What could not be observed', answer.not_observed],
                    ].map(([title, items]) => (
                        <section key={String(title)}>
                            <h3 className="font-semibold">{title}</h3>
                            {Array.isArray(items) && items.length ? (
                                <ul className="list-inside list-disc">
                                    {items.map((item, i) => (
                                        <li key={i}>{item}</li>
                                    ))}
                                </ul>
                            ) : (
                                <p>None reported.</p>
                            )}
                        </section>
                    ))}
                {canApprove && callId && enabled === true && answer.review_available && (
                    <button className="rounded border px-3 py-2" onClick={() => void submit('Review this setting', callId, true)}>
                        Review this setting
                    </button>
                )}
                {canApprove && Array.isArray(answer.proposals) && answer.proposals.filter(validRef).slice(0,3).map(ref=>
                    <ProposalCard key={ref.id+':'+ref.version+':'+ref.content_hash} reference={ref}/>)}
                </section>
            )}
        </Modal>
    );
}
