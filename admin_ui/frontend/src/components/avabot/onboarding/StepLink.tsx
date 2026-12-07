import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button, Field, Select, TextInput } from '../../ui';
import { LANGUAGES } from '../../../utils/languages';
import { focusRing } from '../../ui/fieldControl';
import type { BotStatus } from '../BotSetup';
import { copyTextToClipboard } from '../../../utils/clipboard';
import { httpStatus, issueCode, listLinks, setReplyLanguage, welcomePreview, type Channel, type LinkCode } from '../../../api/avaBotOnboarding';
import type { WhatsAppMode } from './useOnboardingState';
import { externalLink, Foot, Line, ProfileLink, StepTitle } from './parts';
import QrCode from './QrCode';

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

export default function StepLink({channel, wamode, status, named, botName, bizName, language, onNames, onBack, onNext, onOpenProfile}: {
    channel: Channel; wamode: WhatsAppMode; status: BotStatus | null; named: boolean; botName: string; bizName: string; language: string;
    onNames: (names: {botName?: string; bizName?: string; language?: string}) => void; onBack: () => void; onNext: () => void;
    onOpenProfile: () => void;
}) {
    // Names already saved in Profile are shown as a confirmation line; "Edit here" reveals the fields.
    const [savedNames, setSavedNames] = useState(false);
    const [editing, setEditing] = useState(false);
    const [code, setCode] = useState<LinkCode | null>(null);
    const [copied, setCopied] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [nameError, setNameError] = useState('');
    const [expired, setExpired] = useState(false);
    const [linked, setLinked] = useState(false);
    const [preview, setPreview] = useState<string | null>(null);
    const [languageError, setLanguageError] = useState('');
    const baseline = useRef<Set<string>>(new Set());
    const profile = useRef<Profile | null>(null);
    const saving = useRef<Promise<boolean>>(Promise.resolve(true));
    const names = useRef({botName, bizName});
    names.current = {botName, bizName};
    const issued = useRef(false);
    const own = channel === 'whatsapp' && wamode === 'own';

    async function loadProfile() {
        if (profile.current) return profile.current;
        try {
            const {data} = await axios.get<Profile>('/api/chat/business-profile');
            if (data?.profile && typeof data.version === 'string') profile.current = data;
        } catch { /* names are saved on the next attempt */ }
        return profile.current;
    }
    /** Save the names before the first message is sent; serialised so edits never race each other. */
    function saveNames() {
        saving.current = saving.current.then(async () => {
            const saved = await loadProfile();
            if (!saved) return true;
            const bot = names.current.botName.trim(), biz = names.current.bizName.trim();
            const nextBot = bot === 'AVA' && !saved.profile.bot_name ? '' : bot;
            if ((saved.profile.bot_name ?? '') === nextBot && (saved.profile.business_name ?? '') === biz) return true;
            const next = {...saved.profile, bot_name: nextBot, business_name: biz};
            try {
                const {data} = await axios.put<Profile>('/api/chat/business-profile', {expected: saved.version, profile: next});
                profile.current = data?.profile && typeof data.version === 'string' ? data : {...saved, profile: next};
                setNameError('');
                return true;
            } catch { setNameError('AVA could not save the names.'); return false; }
        });
        return saving.current;
    }

    async function issue() {
        setBusy(true); setError(''); setExpired(false); setCopied('');
        try {
            try { baseline.current = new Set((await listLinks()).map(row => row.id)); } catch { baseline.current = new Set(); }
            const next = await issueCode(channel);
            if (!next?.code || next.expires_at * 1000 <= Date.now()) { setCode(null); setExpired(true); return; }
            setCode(next);
        } catch (failure) {
            const statusCode = httpStatus(failure);
            setError(statusCode === 429 ? 'Too many link codes. Wait ten minutes, then try again.'
                : statusCode === 403 ? `${APPS[channel]} is not ready yet. Wait a moment, then try again.` : 'AVA could not create a link code.');
        } finally { setBusy(false); }
    }

    useEffect(() => {
        if (!named) return;
        loadProfile().then(data => {
            if (!data) return;
            if (data.profile.business_name) {
                // Profile is the source of truth once it holds a business name: show it for confirmation.
                onNames({botName: data.profile.bot_name || 'AVA', bizName: data.profile.business_name});
                setSavedNames(true);
                return;
            }
            if (names.current.botName === 'AVA' && data.profile.bot_name) onNames({botName: data.profile.bot_name});
        });
        if (!issued.current) { issued.current = true; void issue(); }
        // Runs once per step visit: prefill from the saved profile and issue the link code.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [named]);

    // Save typed names shortly after the operator stops typing, so a scan from the phone greets with them.
    useEffect(() => {
        if (!named) return;
        const timer = window.setTimeout(() => void saveNames(), 800);
        return () => window.clearTimeout(timer);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [botName, bizName, named]);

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

    // The link exists now, so a chosen language can be stored on it (Auto needs nothing).
    async function saveLanguage() {
        if (!language) return;
        setLanguageError('');
        try { await setReplyLanguage(channel, language); }
        catch { setLanguageError('AVA could not save the reply language.'); }
    }
    useEffect(() => {
        if (linked) void saveLanguage();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [linked]);

    const url = code ? openUrl(channel, code, status) : null;
    const label = channel === 'telegram' ? 'Open in Telegram' : channel === 'slack' ? 'Open AVA in Slack' : own ? 'Open your own chat' : 'Open chat';
    const digits = (status?.channels?.whatsapp.sending_number ?? '').replace(/\D/g, '');
    const manual = channel === 'telegram' ? `In Telegram, find ${status?.telegram_username ? '@' + status.telegram_username : 'your bot'}, press Start and send this code:`
        : channel === 'slack' ? 'In Slack, open AVA’s Messages tab and send this code:'
        : `Send this code to ${digits ? '+' + digits : 'the number'} from your WhatsApp:`;
    const bubbleName = botName.trim() || 'AVA';
    // The link (open button, QR and code) waits for a business name so the first message greets with it.
    const ready = !!bizName.trim();
    const fallback = `Hi, I’m ${bubbleName}. ${bizName.trim() ? `I look after the phones for ${bizName.trim()}.` : 'I look after your phones.'}\nWhat would you like to know first? Calls, trunks, settings, anything in your own words.`;
    if (!named) return <div>
        <StepTitle title="Link your own chat" lead="AVA sends your first message there."/>
        <Line tone="err" action={<Link className={externalLink} to="/users">Open Users</Link>}>Linking needs your named AVA account. Sign in with it instead of the recovery sign-in.</Line>
        <Foot onBack={onBack}><Button disabled>Continue</Button></Foot>
    </div>;
    return <div>
        <StepTitle title="Link your own chat" lead={linked ? 'Done. Here is the first message.' : 'Name your assistant, then link.'}/>
        {!linked && <>
            {savedNames && !editing && <p className="mt-4 text-sm">
                Assistant <ProfileLink onOpen={onOpenProfile}>{bubbleName}</ProfileLink> · business <ProfileLink onOpen={onOpenProfile}>{bizName.trim()}</ProfileLink>
                {' · change under '}<ProfileLink onOpen={onOpenProfile}>Profile</ProfileLink>
                {' · '}<button type="button" className={'text-brand-text underline underline-offset-2 ' + focusRing} onClick={() => setEditing(true)}>Edit here</button>
            </p>}
            <div className="mt-4 flex flex-wrap gap-4">
                {(!savedNames || editing) && <>
                <Field label="Assistant’s name" help="The name AVA uses in your chat. Leave it as AVA if you like.">
                    <TextInput maxLength={60} value={botName} onChange={e => onNames({botName: e.target.value})} onBlur={() => void saveNames()} className="w-48"/></Field>
                <Field className="min-w-[14rem] flex-1 space-y-2" label="Your business" help="Used in AVA’s greeting, such as the name callers know you by.">
                    <TextInput maxLength={100} value={bizName} onChange={e => onNames({bizName: e.target.value})} onBlur={() => void saveNames()}/></Field>
                </>}
                <Field label="Reply language" help="Auto answers in the language your chat app uses. Pick one to always get replies in it.">
                    <Select value={language} onChange={e => onNames({language: e.target.value})}>
                        <option value="">Auto · follows your chat app</option>
                        {LANGUAGES.map(([code, name]) => <option key={code} value={code}>{name}</option>)}
                    </Select></Field>
            </div>
            {nameError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void saveNames()}>Try again</Button>}>{nameError}</Line>}
            {busy && !code && <Line tone="wait">Preparing your link…</Line>}
            {code && !ready && <>
                <Line tone="quiet">Enter your business name first.</Line>
                <div className="mt-3"><Button disabled>{label}</Button></div>
            </>}
            {code && ready && <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-[auto_1fr]">
                {url?.startsWith('https://') && <figure className="flex flex-col items-center gap-2">
                    <QrCode value={url} label={`QR code to link ${APPS[channel]}`}/>
                    <figcaption className="text-xs text-muted-foreground">Or scan with your phone</figcaption>
                </figure>}
                <div className="space-y-3">
                    {url && <a className={'inline-flex items-center justify-center rounded-lg border border-transparent bg-brand px-3 py-2 text-sm font-medium text-brand-foreground hover:brightness-105 ' + focusRing}
                        href={url} target="_blank" rel="noreferrer" onClick={() => void saveNames()}>{label}</a>}
                    <p className="text-sm">{manual}</p>
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                        <code className="select-all rounded border bg-muted px-3 py-1.5 font-mono">{code.code}</code>
                        <Button size="sm" variant="secondary" onClick={() => void copyTextToClipboard(code.code).then(ok => setCopied(ok ? 'Code copied.' : 'Select the code and copy it.'))}>Copy</Button>
                        <span className="text-xs text-muted-foreground">Expires at <time dateTime={new Date(code.expires_at * 1000).toISOString()}>
                            {new Date(code.expires_at * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})}</time></span>
                        {copied && <span role="status" className="text-xs">{copied}</span>}
                    </div>
                </div>
            </div>}
            <p className="mt-3 text-xs text-muted-foreground">{UNLOCK[channel]}</p>
            {expired && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void issue()}>Get a new code</Button>}>This link code expired.</Line>}
            {error && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void issue()}>Try again</Button>}>{error}</Line>}
        </>}
        {linked && <>
            <Line tone="ok">Linked · AVA sent you a first message.</Line>
            {languageError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void saveLanguage()}>Try again</Button>}>{languageError}</Line>}
            <div className="mt-3 max-w-md rounded-xl border bg-surface-1 p-4 text-sm">
                <p className="text-xs font-semibold">{bubbleName}{bizName.trim() ? ' · ' + bizName.trim() : ''}</p>
                <p className="mt-1 whitespace-pre-line">{own && <b className="text-brand-text">{bubbleName}: </b>}{preview ?? fallback}</p>
            </div>
        </>}
        <Foot onBack={onBack}><Button disabled={!linked} onClick={onNext}>Continue</Button></Foot>
    </div>;
}
