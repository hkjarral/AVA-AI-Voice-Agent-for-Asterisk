import SavedChatNotes from './SavedChatNotes';
import { languageName } from '../../utils/languages';
import ExternalSetupGuide from '../avabot/ExternalSetupGuide';
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import {Link as PageLink} from 'react-router-dom';
import { Button, Field, Select } from '../ui';

const apps = { telegram: 'Telegram', slack: 'Slack', whatsapp: 'WhatsApp' };
type Channel = keyof typeof apps;
type Link = { id: string; channel: Channel; external_id: string; effective_language?: string | null };
type Readiness = Partial<Record<Channel,'ready'|'waiting'|'not_ready'|'limited'|'paused'>>;
type LinkSnapshot = {links: Link[]; readiness: Readiness};
type Code = { code: string; expires_at: number; expected_link_id?: string; start_url?: string };

function LinkingSteps({code, channel, done}: {code: Code; channel: Channel; done: () => void}) {
    const [copyStatus, setCopyStatus] = useState('');
    const expires = new Date(code.expires_at * 1000);
    const telegramLink = channel === 'telegram' && code.start_url &&
        /^https:\/\/t\.me\/[A-Za-z0-9_]+\?start=avl_[A-Za-z0-9_-]+$/.test(code.start_url)
        ? code.start_url : null;

    async function copy() {
        try {
            await navigator.clipboard.writeText(code.code);
            setCopyStatus('Code copied.');
        } catch {
            setCopyStatus('Select the code in the box and copy it manually.');
        }
    }

    return <div className="min-w-0 space-y-3 rounded-lg border p-4">
        <p className="text-sm">This private code expires at{' '}
            <time dateTime={expires.toISOString()}>{expires.toLocaleTimeString([], {hour:'numeric',minute:'2-digit'})}</time>.
        </p>
        <ol aria-label={`Link ${apps[channel]} in a direct message`} className="list-decimal space-y-4 pl-6 marker:font-semibold">
            {telegramLink && <li>
                <p>Tap Link in Telegram, then press Start in your bot’s private chat.</p>
                <a className="mt-2 inline-flex rounded-lg bg-brand px-3 py-2 font-medium text-brand-foreground focus-visible:outline"
                    href={telegramLink} target="_blank" rel="noreferrer">Link in Telegram</a>
            </li>}
            <li>
                <p>{telegramLink ? 'Or copy this code and send it to your bot in a private message.' :
                    `Copy this code and send it to your bot in a private message on ${apps[channel]}.`}</p>
                <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
                    <code className="block max-w-full select-all break-all rounded border bg-muted px-3 py-2">{code.code}</code>
                    <Button variant="secondary" onClick={()=>void copy()}>Copy code</Button>
                </div>
                {copyStatus && <p role="status" className="mt-1 text-sm">{copyStatus}</p>}
            </li>
            <li>
                <p>Return here after linking. This box closes when your chat appears. You can also select Done to close it and refresh your chats.</p>
                <Button variant="secondary" className="mt-2" onClick={done}>Done</Button>
            </li>
        </ol>
    </div>;
}

function readinessMessage(channel: Channel, state: Readiness[Channel], loading: boolean) {
    const location = channel === 'telegram' ? 'Overview' : 'Channels';
    if (state === 'limited') return 'Too many linking codes. Use a code you already have or try again in ten minutes.';
    if (state === 'paused') return 'AVA Bot has paused chat. Ask an administrator to check the license under AVA Bot → Overview. This page will check again.';
    if (state === 'not_ready') return `AVA is waiting for ${apps[channel]} to report that it is ready. Ask an administrator to check AVA Bot → ${location}. This page will check again.`;
    if (state === 'waiting') return `${apps[channel]} has not verified this connection yet. Ask an administrator to check AVA Bot → ${location}. This page will check again.`;
    return loading ? 'Checking whether you can create a linking code…' : 'AVA could not confirm whether this chat can be linked. Check the connection again.';
}

function linkingError(status: number | undefined, channel: Channel, removing: boolean) {
    if (status === 401) return 'Your session has expired. Sign in again with your named operator account.';
    if (status === 503) return 'Chat link storage is unavailable. Ask your administrator to check Admin storage, then retry.';
    if (removing) {
        if (status === 404) return 'This link is already gone. Select Refresh links to see your current chats.';
        return 'AVA could not confirm the unlink. Select Refresh links and check whether the account is still listed before retrying.';
    }
    if (status === 403) {
        const location = channel === 'telegram' ? 'Overview' : 'Channels';
        return `${apps[channel]} must be verified before AVA can issue a code. Ask an administrator to check AVA Bot → ${location} for the ready status, then select Create linking code again.`;
    }
    if (status === 429) return 'Too many linking codes. Use a code you already have or try again in ten minutes.';
    return 'AVA could not confirm code creation. Check your connection to Admin, then select Create linking code again.';
}

function CompletedCallGuide({capabilities,links,readiness,uncertain}: {
    capabilities:readonly string[];links:Link[]|null;readiness:Readiness;uncertain:boolean;
}) {
    const permitted=capabilities.includes('calls.read')&&capabilities.includes('calls.content');
    return <section aria-label="Completed-call messages" className="space-y-2 border-t pt-4 text-sm">
        <h3 className="font-semibold">Completed-call messages</h3>
        {!permitted ? <p>Ask your AVA administrator for permission to read call history and call content before choosing completed-call messages.</p>
            : uncertain||links===null ? <p>Wait for your linked account list to be confirmed. If it cannot be loaded, select Refresh links above.</p>
            : !links.length ? <p>Link your own account above first. You choose completed-call messages in that direct chat.</p>
            : !links.some(link=>readiness[link.channel]==='ready') ? <p>Your chat is linked, but its connection is not ready. Ask an administrator to check the AVA Bot connection, then refresh your links.</p>
            : <ol className="list-decimal space-y-2 pl-5">
                <li>Open a ready linked direct chat and send <code>feed</code>.</li>
                <li>Choose <strong>Every call</strong>, or reply <strong>Every call</strong> if no buttons appear. Check AVA&apos;s reply for your saved choice and quiet hours.</li>
                <li>After a normal incoming Agent call ends, find it in <PageLink to="/history" className="text-brand-text underline">Call History</PageLink>, then look for its card in your own chat. If it is missing, check your feed settings and ask an administrator to check delivery.</li>
            </ol>}
        <p className="text-muted-foreground">These are personal call messages; administrator alerts and outgoing phone-line checks are separate.</p>
    </section>;
}

export default function MyChatPanel({ named, telegramOnly = false, capabilities, onLinkedCount }: { named: boolean; telegramOnly?: boolean; capabilities?:readonly string[];
    /** Reports how many chats are linked (null until confirmed), for page summaries. */
    onLinkedCount?: (count: number | null) => void }) {
    const [channel, setChannel] = useState<Channel>('telegram');
    const [links, setLinks] = useState<Link[] | null>(null);
    const [readiness, setReadiness] = useState<Readiness>({});
    const [loadError, setLoadError] = useState(false);
    const [expired, setExpired] = useState(false);
    const [code, setCode] = useState<Code | null>(null);
    const [removing, setRemoving] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [revision, setRevision] = useState(0);
    const [error, setError] = useState('');
    const mutation = useRef<AbortController | null>(null);

    useEffect(() => {
        if (!named) {
            mutation.current?.abort();
            mutation.current = null;
            setBusy(false);
            setCode(null);
            setLinks(null);
            setReadiness({});
            setRemoving(null);
            setError('');
            setExpired(false);
            return;
        }
        const controller = new AbortController();
        const expected = code?.expected_link_id;
        let timer: number;
        let reading = false;
        async function refresh() {
            if (reading || controller.signal.aborted) return;
            window.clearTimeout(timer);
            reading = true;
            let delay = expected ? 2000 : 5000;
            try {
                const {data} = await axios.get<LinkSnapshot | Link[]>('/api/chat/me/links', {
                    params: {include_readiness:true}, signal:controller.signal,
                });
                if (controller.signal.aborted) return;
                const rows = Array.isArray(data) ? data : data?.links;
                if (!Array.isArray(rows)) throw new Error();
                const availability = Array.isArray(data) ? {} : (data.readiness ?? {});
                setLinks(rows);
                setReadiness(availability);
                setLoadError(false);
                if (!expected && availability[channel] === 'ready') delay = 15000;
                if (availability[channel] === 'waiting' ||
                    (expected && rows.some(link => link.channel === channel && link.id === expected))) {
                    setCode(null);
                }
            } catch (cause) {
                if (controller.signal.aborted) return;
                setLoadError(true);
                setReadiness({});
                const status = axios.isAxiosError(cause) ? cause.response?.status : undefined;
                if (status === 401 || status === 403) {
                    setLinks(null);
                    setCode(null);
                }
            } finally {
                reading = false;
            }
            if (!controller.signal.aborted) timer = window.setTimeout(refresh, delay);
        }
        void refresh();
        if (expected) window.addEventListener('focus', refresh);
        return () => {
            controller.abort();
            window.clearTimeout(timer);
            window.removeEventListener('focus', refresh);
        };
    }, [named, channel, revision, code?.expected_link_id]);
    useEffect(() => () => mutation.current?.abort(), []);
    useEffect(() => { onLinkedCount?.(links ? links.length : null); }, [links, onLinkedCount]);
    useEffect(() => {
        if (!code) return;
        const timer = window.setTimeout(
            () => { setCode(null); setExpired(true); },
            Math.max(0, code.expires_at * 1000 - Date.now())
        );
        return () => window.clearTimeout(timer);
    }, [code]);

    async function change(linkId?: string) {
        if (mutation.current || !named || (!linkId && readiness[channel] !== 'ready')) return;
        const controller = new AbortController();
        mutation.current = controller;
        setBusy(true);
        setExpired(false);
        setError('');
        setCode(null);
        try {
            if (linkId) {
                await axios.delete('/api/chat/me/links/' + encodeURIComponent(linkId), {
                    signal: controller.signal,
                });
                if (!controller.signal.aborted) {
                    setRemoving(null);
                    setRevision(v => v + 1);
                }
            } else {
                const { data } = await axios.post<Code>(
                    '/api/chat/me/codes',
                    { channel },
                    { signal: controller.signal }
                );
                if (!controller.signal.aborted) {
                    if (data.expires_at * 1000 > Date.now()) setCode(data);
                    else setExpired(true);
                }
            }
        } catch (e) {
            if (!controller.signal.aborted) {
                const status = axios.isAxiosError(e) ? e.response?.status : undefined;
                setError(linkingError(status, channel, !!linkId));
                if (!linkId && (status === 403 || status === 429)) {
                    setReadiness(current => ({...current, [channel]:status === 429 ? 'limited' : 'waiting'}));
                    setRevision(v => v + 1);
                }
            }
        } finally {
            if (!controller.signal.aborted) setBusy(false);
            if (mutation.current === controller) mutation.current = null;
        }
    }

    return (
        <section aria-label="My chat" className="space-y-4 rounded-lg border bg-card p-5">
            <h2 className="text-lg font-semibold">My chat</h2>
            {!named ? (
                <p>Sign in with a named operator account to link a chat.</p>
            ) : (
                <>
                    <p className="text-sm text-muted-foreground">
                        Link your account in a direct message. Your chat provider stores messages
                        you send and receive.
                    </p>
                    <ExternalSetupGuide title="Link your own chat account"/>
                    <div className="flex flex-wrap items-end gap-3">
                        <Field label="Chat app" help="Choose the chat service to link to this operator account.">
                            <Select
                                value={channel}
                                disabled={busy}
                                onChange={e => {
                                    setChannel(e.target.value as Channel);
                                    setCode(null);
                                    setError('');
                                    setExpired(false);
                                }}
                            >
                                {Object.entries(apps).filter(([key]) => !telegramOnly || key === 'telegram').map(([key, name]) => (
                                    <option key={key} value={key}>
                                        {name}
                                    </option>
                                ))}
                            </Select>
                        </Field>
                        {!code && <Button variant="secondary" disabled={busy || readiness[channel] !== 'ready'} onClick={() => void change()}>
                            Create linking code
                        </Button>}
                    </div>
                    {!code && !error && !loadError && readiness[channel] !== 'ready' && <div className="space-y-2">
                        <p role="status">
                            {readinessMessage(channel, readiness[channel], links === null)}
                        </p>
                        {links !== null && <Button variant="secondary" onClick={()=>setRevision(v=>v+1)}>Check again</Button>}
                    </div>}
                    {expired && <p role="status">This linking code expired. Select Create linking code and use the new code in your bot’s private chat.</p>}
                    {code && <LinkingSteps key={code.code} code={code} channel={channel} done={() => {
                        setCode(null);
                        setRevision(v => v + 1);
                    }}/>}
                    {(error || loadError) && (
                        <p role="alert">
                            {error || 'AVA could not load your linked chats. Check your Admin connection and select Refresh links.'}{' '}
                            <Button variant="ghost" onClick={() => { setError(''); setRevision(v => v + 1); }}>
                                Refresh links
                            </Button>
                        </p>
                    )}
                    {links === null && !error && !loadError && <p>Loading linked chats…</p>}
                    {links?.length === 0 && <p>You have no linked chats.</p>}
                    {links && links.length > 0 && (
                        <ul className="divide-y">
                            {links.map(link => (
                                <li
                                    key={link.id}
                                    className="flex flex-wrap items-center gap-3 py-2"
                                >
                                    <span>
                                        {apps[link.channel]} · {link.external_id}{link.effective_language ? ' · replies in ' + languageName(link.effective_language) : ''}
                                    </span>
                                    {removing === link.id ? (
                                        <>
                                            <Button
                                                variant="secondary"
                                                disabled={busy}
                                                onClick={() => void change(link.id)}
                                            >
                                                Confirm unlink
                                            </Button>
                                            <Button
                                                variant="ghost"
                                                disabled={busy}
                                                onClick={() => setRemoving(null)}
                                            >
                                                Cancel
                                            </Button>
                                        </>
                                    ) : (
                                        <Button
                                            variant="secondary"
                                            aria-label={'Unlink ' + link.external_id}
                                            disabled={busy}
                                            onClick={() => setRemoving(link.id)}
                                        >
                                            Unlink
                                        </Button>
                                    )}
                                </li>
                            ))}
                        </ul>
                    )}
                    {!telegramOnly && capabilities !== undefined && <CompletedCallGuide capabilities={capabilities}
                        links={links} readiness={readiness} uncertain={busy||loadError}/>}
                    {!telegramOnly && <SavedChatNotes key={revision}/>}
                </>
            )}
        </section>
    );
}
