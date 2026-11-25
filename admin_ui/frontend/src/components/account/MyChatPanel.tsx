import ExternalSetupGuide from '../avabot/ExternalSetupGuide';
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Button, Field, Select } from '../ui';

const apps = { telegram: 'Telegram', slack: 'Slack', whatsapp: 'WhatsApp' };
type Channel = keyof typeof apps;
type Link = { id: string; channel: Channel; external_id: string };
type Code = { code: string; expires_at: number; start_url?: string };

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

export default function MyChatPanel({ named, telegramOnly = false }: { named: boolean; telegramOnly?: boolean }) {
    const [channel, setChannel] = useState<Channel>('telegram');
    const [links, setLinks] = useState<Link[] | null>(null);
    const [code, setCode] = useState<Code | null>(null);
    const [removing, setRemoving] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [revision, setRevision] = useState(0);
    const [error, setError] = useState('');
    const mutation = useRef<AbortController | null>(null);

    useEffect(() => {
        if (!named) return;
        const controller = new AbortController();
        setError('');
        axios
            .get<Link[]>('/api/chat/me/links', { signal: controller.signal })
            .then(({ data }) => {
                if (!controller.signal.aborted) {
                    if (!Array.isArray(data)) throw new Error();
                    setLinks(data);
                }
            })
            .catch(() => {
                if (!controller.signal.aborted) setError('AVA could not load your linked chats. Check your Admin connection and select Refresh links.');
            });
        return () => controller.abort();
    }, [named, revision]);
    useEffect(() => () => mutation.current?.abort(), []);
    useEffect(() => {
        if (!code) return;
        const timer = window.setTimeout(
            () => setCode(null),
            Math.max(0, code.expires_at * 1000 - Date.now())
        );
        return () => window.clearTimeout(timer);
    }, [code]);

    async function change(linkId?: string) {
        if (mutation.current || !named) return;
        const controller = new AbortController();
        mutation.current = controller;
        setBusy(true);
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
                if (!controller.signal.aborted && data.expires_at * 1000 > Date.now())
                    setCode(data);
            }
        } catch (e) {
            if (!controller.signal.aborted)
                setError(linkingError(axios.isAxiosError(e) ? e.response?.status : undefined, channel, !!linkId));
        } finally {
            if (!controller.signal.aborted) setBusy(false);
            mutation.current = null;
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
                        <Field label="Chat app">
                            <Select
                                value={channel}
                                disabled={busy}
                                onChange={e => {
                                    setChannel(e.target.value as Channel);
                                    setCode(null);
                                }}
                            >
                                {Object.entries(apps).filter(([key]) => !telegramOnly || key === 'telegram').map(([key, name]) => (
                                    <option key={key} value={key}>
                                        {name}
                                    </option>
                                ))}
                            </Select>
                        </Field>
                        <Button variant="secondary" disabled={busy} onClick={() => void change()}>
                            Create linking code
                        </Button>
                    </div>
                    {code && (
                        <div role="status" className="space-y-1">
                            <p>
                                Send this code to the AVA bot in a direct message on {apps[channel]}
                                . It expires in ten minutes.
                            </p>
                            <code className="select-all">{code.code}</code>
                            {code.start_url && /^https:\/\/t\.me\/[A-Za-z0-9_]+\?start=avl_[A-Za-z0-9_-]+$/.test(code.start_url) && (
                                <a className="text-primary underline" href={code.start_url} target="_blank" rel="noreferrer">Link in Telegram</a>
                            )}
                            <Button
                                variant="secondary"
                                onClick={() => {
                                    setCode(null);
                                    setRevision(v => v + 1);
                                }}
                            >
                                Done
                            </Button>
                        </div>
                    )}
                    {error && (
                        <p role="alert">
                            {error}{' '}
                            <Button variant="ghost" onClick={() => setRevision(v => v + 1)}>
                                Refresh links
                            </Button>
                        </p>
                    )}
                    {links === null && !error && <p>Loading linked chats…</p>}
                    {links?.length === 0 && <p>You have no linked chats.</p>}
                    {links && links.length > 0 && (
                        <ul className="divide-y">
                            {links.map(link => (
                                <li
                                    key={link.id}
                                    className="flex flex-wrap items-center gap-3 py-2"
                                >
                                    <span>
                                        {apps[link.channel]} · {link.external_id}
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
                </>
            )}
        </section>
    );
}
