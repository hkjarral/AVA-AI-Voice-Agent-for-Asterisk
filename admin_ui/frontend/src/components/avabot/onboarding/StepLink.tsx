import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button, Field, TextInput } from '../../ui';
import type { BotStatus } from '../BotSetup';
import { copyTextToClipboard } from '../../../utils/clipboard';
import { httpStatus, issueCode, listLinks, welcomePreview, type Channel, type LinkCode } from '../../../api/avaBotOnboarding';
import type { WhatsAppMode } from './useOnboardingState';
import { externalLink, Foot, Line, StepTitle } from './parts';

type Profile = {profile: Record<string, string>; version: string};
const APPS: Record<Channel, string> = {telegram: 'Telegram', slack: 'Slack', whatsapp: 'WhatsApp'};
const UNLOCK: Record<Channel, string> = {
    telegram: 'Continue unlocks after you press Start in Telegram.',
    slack: 'Continue unlocks after you send the code in AVA’s Messages tab.',
    whatsapp: 'Continue unlocks after you send the code to the number.',
};

function openUrl(channel: Channel, code: LinkCode, status: BotStatus | null) {
    if (channel === 'telegram') return code.start_url && /^https:\/\/t\.me\/[A-Za-z0-9_]+\?start=[A-Za-z0-9_-]+$/.test(code.start_url) ? code.start_url : null;
    if (channel === 'slack') {
        const derived = status?.channels?.slack.derived;
        const team = derived?.team_id ?? status?.channels?.slack.team_id, app = derived?.app_id ?? status?.channels?.slack.app_id;
        return team && app ? `slack://app?team=${encodeURIComponent(team)}&id=${encodeURIComponent(app)}` : null;
    }
    const digits = (status?.channels?.whatsapp.sending_number ?? '').replace(/\D/g, '');
    return digits ? `https://wa.me/${digits}?text=${encodeURIComponent(code.code)}` : null;
}

export default function StepLink({channel, wamode, status, named, botName, bizName, onNames, onBack, onNext}: {
    channel: Channel; wamode: WhatsAppMode; status: BotStatus | null; named: boolean; botName: string; bizName: string;
    onNames: (names: {botName?: string; bizName?: string}) => void; onBack: () => void; onNext: () => void;
}) {
    const [profile, setProfile] = useState<Profile | null>(null);
    const [code, setCode] = useState<LinkCode | null>(null);
    const [url, setUrl] = useState<string | null>(null);
    const [showCode, setShowCode] = useState(false);
    const [copied, setCopied] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [expired, setExpired] = useState(false);
    const [linked, setLinked] = useState(false);
    const [preview, setPreview] = useState<string | null>(null);
    const baseline = useRef<Set<string>>(new Set());
    const own = channel === 'whatsapp' && wamode === 'own';

    useEffect(() => {
        if (!named) return;
        axios.get<Profile>('/api/chat/business-profile').then(({data}) => {
            if (!data?.profile || typeof data.version !== 'string') return;
            setProfile(data);
            if (botName === 'AVA' && data.profile.bot_name) onNames({botName: data.profile.bot_name});
            if (!bizName && data.profile.business_name) onNames({bizName: data.profile.business_name});
        }).catch(() => undefined);
        // Prefill once from the saved profile; later edits belong to the operator.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [named]);

    useEffect(() => {
        if (!code || linked) return;
        let stop = false;
        const poll = async () => {
            try {
                const rows = await listLinks();
                const found = rows.some(row => code.expected_link_id ? row.id === code.expected_link_id : row.channel === channel && !baseline.current.has(row.id));
                if (found && !stop) setLinked(true);
            } catch { /* keep polling */ }
        };
        const timer = window.setInterval(() => void poll(), 2000);
        const expiry = window.setTimeout(() => { if (!stop) { setExpired(true); setCode(null); } }, Math.max(0, code.expires_at * 1000 - Date.now()));
        return () => { stop = true; window.clearInterval(timer); window.clearTimeout(expiry); };
    }, [code, linked, channel]);

    useEffect(() => {
        if (!linked) return;
        welcomePreview().then(setPreview).catch(() => setPreview(null));
    }, [linked]);

    async function link() {
        setBusy(true); setError(''); setExpired(false); setShowCode(false);
        try {
            // The names typed here must be saved even if the profile had not loaded yet.
            let current = profile;
            if (!current) {
                try { const {data} = await axios.get<Profile>('/api/chat/business-profile'); current = data?.profile && typeof data.version === 'string' ? data : null; }
                catch { current = null; }
            }
            if (current && (current.profile.bot_name !== botName.trim() || current.profile.business_name !== bizName.trim())) {
                const saved = current;
                const next = {...saved.profile, bot_name: botName.trim() === 'AVA' && !saved.profile.bot_name ? '' : botName.trim(), business_name: bizName.trim()};
                try { const {data} = await axios.put<Profile>('/api/chat/business-profile', {expected: saved.version, profile: next}); setProfile(data?.profile ? data : {...saved, profile: next}); }
                catch { setError('AVA could not save the names.'); return; }
            }
            try { baseline.current = new Set((await listLinks()).map(row => row.id)); } catch { baseline.current = new Set(); }
            const issued = await issueCode(channel);
            if (!issued?.code || issued.expires_at * 1000 <= Date.now()) { setExpired(true); return; }
            setCode(issued);
            const target = openUrl(channel, issued, status);
            setUrl(target);
            if (target) window.open(target, '_blank', 'noopener,noreferrer');
            else setShowCode(true);
        } catch (failure) {
            const statusCode = httpStatus(failure);
            setError(statusCode === 429 ? 'Too many link codes. Wait ten minutes, then try again.'
                : statusCode === 403 ? `${APPS[channel]} is not ready yet. Wait a moment, then try again.` : 'AVA could not create a link code.');
        } finally { setBusy(false); }
    }

    const label = channel === 'telegram' ? 'Open in Telegram' : channel === 'slack' ? 'Open AVA in Slack' : own ? 'Open your own chat' : 'Open chat';
    const bubbleName = botName.trim() || 'AVA';
    const fallback = `Hi, I’m ${bubbleName}${bizName.trim() ? `, your assistant for ${bizName.trim()}` : ', your assistant'}. I’ll keep you posted and answer your questions, even when you’re away.`;
    if (!named) return <div>
        <StepTitle title="Link your own chat" lead="AVA sends your first message there."/>
        <Line tone="err" action={<Link className={externalLink} to="/users">Open Users</Link>}>Linking needs your named AVA account. Sign in with it instead of the recovery sign-in.</Line>
        <Foot onBack={onBack}><Button disabled>Continue</Button></Foot>
    </div>;
    return <div>
        <StepTitle title="Link your own chat" lead={linked ? 'Done. Here is the first message.' : 'Name your assistant, then link. One tap.'}/>
        {!linked && <>
            <div className="mt-4 flex flex-wrap gap-4">
                <Field label="Assistant’s name" help="The name AVA uses in your chat. Leave it as AVA if you like.">
                    <TextInput maxLength={60} value={botName} onChange={e => onNames({botName: e.target.value})} className="w-48"/></Field>
                <Field className="min-w-[14rem] flex-1 space-y-2" label="Your business" help="Used in AVA’s greeting, such as the name callers know you by.">
                    <TextInput maxLength={100} value={bizName} onChange={e => onNames({bizName: e.target.value})}/></Field>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-3">
                <Button loading={busy} disabled={!!code} onClick={() => void link()}>{label}</Button>
                {code && url && <a className={externalLink} href={url} target="_blank" rel="noreferrer">Open again</a>}
                {code && !showCode && <button type="button" className="text-sm underline" onClick={() => setShowCode(true)}>Link didn’t open? Copy the code</button>}
            </div>
            <p className="mt-2 text-xs text-muted-foreground">{UNLOCK[channel]}</p>
            {code && showCode && <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
                <span>Send this code to AVA in {APPS[channel]}:</span>
                <code className="select-all rounded border bg-muted px-3 py-1.5">{code.code}</code>
                <Button size="sm" variant="secondary" onClick={() => void copyTextToClipboard(code.code).then(ok => setCopied(ok ? 'Code copied.' : 'Select the code and copy it.'))}>Copy code</Button>
                <span className="text-xs text-muted-foreground">Expires at <time dateTime={new Date(code.expires_at * 1000).toISOString()}>
                    {new Date(code.expires_at * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})}</time></span>
                {copied && <span role="status" className="text-xs">{copied}</span>}
            </div>}
            {code && <Line tone="wait">Waiting for you to send the code in {APPS[channel]}…</Line>}
            {expired && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void link()}>Get a new code</Button>}>This link code expired.</Line>}
            {error && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void link()}>Try again</Button>}>{error}</Line>}
        </>}
        {linked && <>
            <Line tone="ok">Linked · AVA sent you a first message.</Line>
            <div className="mt-3 max-w-md rounded-xl border bg-surface-1 p-4 text-sm">
                <p className="text-xs font-semibold">{bubbleName}{bizName.trim() ? ' · ' + bizName.trim() : ''}</p>
                <p className="mt-1 whitespace-pre-line">{own && <b className="text-brand-text">{bubbleName}: </b>}{preview ?? fallback}</p>
            </div>
        </>}
        <Foot onBack={onBack}><Button disabled={!linked} onClick={onNext}>Continue</Button></Foot>
    </div>;
}
