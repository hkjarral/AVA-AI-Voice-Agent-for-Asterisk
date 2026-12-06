import axios from 'axios';
import { useEffect, useState } from 'react';
import { languageName } from '../../../utils/languages';
import { Button, Toggle } from '../../ui';
import HelpTooltip from '../../ui/HelpTooltip';
import { formatDateHuman } from '../../../utils/formatDate';
import { setFeed, type Channel, type Summary } from '../../../api/avaBotOnboarding';
import { Foot, Line, ProfileLink, StepTitle } from './parts';
import AgentInstallState from '../AgentInstallState';

type Alerts = {version: number; enabled: Record<string, boolean>; daily_time?: string | null; registration_reads: boolean;
    selected_extensions: string[]; thresholds: Record<string, number>; kinds: {id: string; available: boolean}[]};

async function applyAlerts(on: boolean) {
    const {data} = await axios.get<Alerts>('/api/chat/alert-settings');
    if (!data?.enabled || !Array.isArray(data.kinds)) throw new Error('Alert settings unavailable');
    const enabled = {...data.enabled};
    for (const kind of data.kinds) if (kind.available) enabled[kind.id] = on;
    if ('daily_all_is_well' in enabled) enabled.daily_all_is_well = on;
    await axios.put('/api/chat/alert-settings', {enabled, daily_time: on ? data.daily_time || '09:00' : data.daily_time ?? null,
        registration_reads: data.registration_reads, selected_extensions: data.selected_extensions, thresholds: data.thresholds, expected: data.version});
}

export default function StepDone({channel, botName, bizName, language, summary, onFinish, onOpenProfile, onRetryInstall, onRefresh}: {
    channel: Channel; botName: string; bizName: string; language: string; summary: Summary | null; onFinish: () => void;
    onOpenProfile: () => void;
    /** Retry optional installation: whichever of the bot and the agent is not running. */
    onRetryInstall?: () => void; onRefresh?: () => void;
}) {
    const [businessDefault, setBusinessDefault] = useState('');
    useEffect(() => {
        if (language) return;
        axios.get<{profile?: {language?: string}}>('/api/chat/business-profile')
            .then(({data}) => setBusinessDefault(languageName(data?.profile?.language))).catch(() => undefined);
    }, [language]);
    const [cards, setCards] = useState(true);
    const [alerts, setAlerts] = useState(true);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const name = botName.trim() || 'AVA';
    async function finish() {
        setBusy(true); setError('');
        try {
            await Promise.all([setFeed(channel, cards ? 'every_call' : 'digest_only'), applyAlerts(alerts)]);
            onFinish();
        } catch { setError('AVA could not save these choices.'); }
        finally { setBusy(false); }
    }
    const license = summary?.license;
    const ends = license?.expires_at ? formatDateHuman(license.expires_at) || license.expires_at : null;
    return <div>
        <StepTitle title={`${name} is live`} lead={`On by default. Change any time, here or by telling ${name}.`}/>
        <div className="mt-4 space-y-3">
            <div className="flex items-start gap-3 rounded-lg border bg-surface-1 p-3">
                <Toggle aria-label="Call cards" checked={cards} onChange={e => setCards(e.target.checked)}/>
                <div><p className="flex items-center gap-1 text-sm font-medium">Call cards<HelpTooltip ariaLabel="Help for Call cards" content="Sent to your own linked chat. Turn off to get one digest a day instead."/></p><p className="text-xs text-muted-foreground">A card after each call: caller, agent, what was discussed, outcome. Off means a daily digest only.</p></div>
            </div>
            <div className="flex items-start gap-3 rounded-lg border bg-surface-1 p-3">
                <Toggle aria-label="Alerts" checked={alerts} onChange={e => setAlerts(e.target.checked)}/>
                <div><p className="flex items-center gap-1 text-sm font-medium">Alerts<HelpTooltip ariaLabel="Help for Alerts" content="Turns on every available alert with a daily summary at 09:00. Fine-tune them under Tools → Alerts."/></p><p className="text-xs text-muted-foreground">Trunk down, calls failing, unanswered transfer, extension offline, call-back requests.</p></div>
            </div>
        </div>
        {bizName.trim() ? <p className="mt-3 text-xs text-muted-foreground">Assistant {name} · business {bizName.trim()} · change under <ProfileLink onOpen={onOpenProfile}>Profile</ProfileLink>.</p>
            : <p className="mt-3 text-xs"><ProfileLink onOpen={onOpenProfile}>Add your business name under Profile</ProfileLink></p>}
        <p className="text-xs text-muted-foreground">Language: {language ? languageName(language) : `Auto · business default ${businessDefault || 'English'}`}</p>
        {license?.state === 'trial' && <p className="text-xs text-muted-foreground">Trial running{ends ? ` · ends ${ends}` : ''} · no card needed now.</p>}
        {summary?.connection && summary.agent && summary.agent.status !== 'unavailable' &&
            <p className="mt-3 text-xs text-muted-foreground">AVA Bot: {summary.connection.status.replace(/_/g, ' ')}</p>}
        <AgentInstallState agent={summary?.agent} onRetry={onRetryInstall} onFixed={onRefresh}/>
        {error && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void finish()}>Try again</Button>}>{error}</Line>}
        <Foot status="Teammates, groups and alerts are on the next screen.">
            <Button loading={busy} onClick={() => void finish()}>Go to AVA Bot</Button>
        </Foot>
    </div>;
}
