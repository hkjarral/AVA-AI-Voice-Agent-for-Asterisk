import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Modal } from '../ui/Modal';
import {TextArea} from '../ui/TextArea';

type Answer = {
    text: string;
    evidence: string[];
    not_observed: string[];
    model: { provider: string; model: string } | null;
};
const eventName = 'ava:ask';
type AskRequest = string | {question: string; submit?: boolean};
export function openAskAva(request?: AskRequest) {
    window.dispatchEvent(new CustomEvent(eventName, { detail: request }));
}

export default function AskAvaDrawer() {
    const [open, setOpen] = useState(false);
    const [callId, setCallId] = useState<string>();
    const [question, setQuestion] = useState('');
    const [answer, setAnswer] = useState<Answer | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState(false);
    const request = useRef<AbortController | null>(null);
    const composerInput = useRef<HTMLTextAreaElement>(null);
    useEffect(() => {
        if (open && !callId) composerInput.current?.focus();
    }, [open,callId]);

    const submit = useCallback(async (prompt: string, id?: string) => {
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        setBusy(true);
        setError(false);
        setAnswer(null);
        try {
            const { data } = await axios.post<Answer>(
                '/api/assistant/ask',
                {
                    question: prompt.trim(),
                    ...(id ? { call_id: id } : {}),
                },
                { signal: controller.signal }
            );
            if (!controller.signal.aborted) setAnswer(data);
        } catch {
            if (!controller.signal.aborted) setError(true);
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
            setCallId(id);
            setQuestion(prompt);
            setAnswer(null);
            setError(false);
            setBusy(false);
            setOpen(true);
            if (id) void submit('Explain this call', id);
            else if (prompt && detail && typeof detail === 'object' && detail.submit) void submit(prompt);
        }
        window.addEventListener(eventName, show);
        return () => {
            window.removeEventListener(eventName, show);
            request.current?.abort();
        };
    }, [submit]);

    const composer = (
        <form
            className="w-full space-y-2"
            onSubmit={event => {
                event.preventDefault();
                if (question.trim() && !busy) void submit(question, callId);
            }}
        >
            <label htmlFor="ask-ava-question" className="block text-sm font-medium">
                Question
            </label>
            <TextArea
                ref={composerInput}
                id="ask-ava-question"
                className="w-full rounded border bg-background p-2"
                value={question}
                maxLength={4000}
                placeholder="Ask about calls, agents or settings"
                rows={2}
                onChange={event => setQuestion(event.target.value)}
            />
            <button
                disabled={busy || !question.trim()}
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
                setOpen(false);
            }}
        >
            {callId && <p className="mb-4 break-all font-mono text-sm text-muted-foreground">Call {callId}</p>}

            {!callId && !answer && !busy && !error && (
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
                    Could not get an answer. Try again.
                </p>
            )}
            {answer && (
                <section aria-label="Answer" aria-live="polite" className="mt-6 space-y-4 border-t pt-4">
                    <p className="whitespace-pre-wrap">{answer.text}</p>
                    <p className="text-sm text-muted-foreground">
                        {answer.model
                            ? answer.model.provider + ' · ' + answer.model.model
                            : 'Explained without a model'}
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
                </section>
            )}
        </Modal>
    );
}
