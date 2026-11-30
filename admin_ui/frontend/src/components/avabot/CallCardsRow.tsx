import { useEffect, useState } from 'react';
import { Field, Select } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { notify } from '../ui/notify';
import { ownLinks, setFeed, type Channel, type ChatLink, type FeedLevel, type LinkFeed } from '../../api/avaBotOnboarding';

const LEVELS: [FeedLevel, string][] = [['every_call', 'Every call'], ['missed_failed', 'Only missed and failed'], ['digest_only', 'Digest only']];
const NAMES: Record<string, string> = {telegram: 'Telegram', slack: 'Slack', whatsapp: 'WhatsApp'};

/** Read-only quiet hours and digest time, for example "Quiet 22:00–06:00 · Digest 18:00". */
function summary(feed: LinkFeed | undefined, digestAt: string | undefined) {
    const parts = [
        ...(feed ? [feed.quiet_start && feed.quiet_end ? 'Quiet ' + feed.quiet_start + '–' + feed.quiet_end : 'No quiet hours'] : []),
        ...(digestAt ? ['Digest ' + digestAt] : []),
    ];
    return parts.length ? parts.join(' · ') : undefined;
}

/** The signed-in person's own call-card level, per linked chat. Quiet hours and digest time are chat commands today. */
export default function CallCardsRow() {
    const [links, setLinks] = useState<ChatLink[] | null>(null);
    const [failed, setFailed] = useState(false);
    const [levels, setLevels] = useState<Partial<Record<Channel, FeedLevel>>>({});
    const [digest, setDigest] = useState<Partial<Record<Channel, string>>>({});
    const [quiet, setQuiet] = useState<Partial<Record<Channel, LinkFeed>>>({});
    const [busy, setBusy] = useState(false);
    useEffect(() => {
        let live = true;
        ownLinks().then(rows => {
            if (!live) return;
            setLinks(rows);
            // Newer builds report each link's saved feed; older ones leave the level unknown.
            const saved = (channel: Channel) => rows.find(link => link.channel === channel && link.feed)?.feed;
            const known = rows.map(link => link.channel).filter((channel, index, all) => all.indexOf(channel) === index && saved(channel));
            setLevels(Object.fromEntries(known.map(channel => [channel, saved(channel)!.level])));
            setDigest(Object.fromEntries(known.map(channel => [channel, saved(channel)!.digest_at])));
            setQuiet(Object.fromEntries(known.map(channel => [channel, saved(channel)!])));
        }).catch(() => { if (live) setFailed(true); });
        return () => { live = false; };
    }, []);
    async function change(channel: Channel, level: FeedLevel) {
        setBusy(true);
        try {
            const data = await setFeed(channel, level) as {level: FeedLevel; digest_at?: string};
            setLevels(old => ({...old, [channel]: data.level}));
            if (data.digest_at) setDigest(old => ({...old, [channel]: data.digest_at!}));
        } catch {
            notify('error', 'AVA could not change your call cards. This chat cannot receive call cards now; try again.');
        } finally { setBusy(false); }
    }
    const channels = [...new Set((links ?? []).map(link => link.channel))];
    return <div className="flex items-start gap-3 py-3" data-tool-row="Your call cards">
        <div className="w-9 flex-none"/>
        <div className="min-w-0 flex-1 space-y-2">
            <div className="flex items-center gap-1 text-sm font-medium">Your call cards<HelpTooltip ariaLabel="About your call cards"
                content="Per person: a card in your direct chat after each call. Quiet hours and the digest time are yours too; set them in your chat with /feed quiet hours 22:00-06:00, /feed quiet hours off or /feed digest at 18:00. Others set their own in their chat."/></div>
            <p className="text-xs text-muted-foreground">To change quiet hours or digest time, send /feed in your chat.</p>
            {failed && <p role="alert" className="text-sm">AVA could not read your linked chats. Refresh the page to try again.</p>}
            {links && !channels.length && <p className="text-sm text-muted-foreground">Link your own chat under People to receive call cards.</p>}
            <div className="grid gap-3 sm:grid-cols-2">
                {channels.map(channel => <Field key={channel} label={'Call cards in ' + (NAMES[channel] ?? channel)}
                    help="Every call sends a card after each call. Only missed and failed skips answered calls. Digest only sends one daily summary."
                    hint={summary(quiet[channel], digest[channel])}>
                    <Select className="w-full max-w-sm" disabled={busy} value={levels[channel] ?? ''}
                        onChange={event => event.target.value && void change(channel, event.target.value as FeedLevel)}>
                        {!levels[channel] && <option value="">Keep the current level</option>}
                        {LEVELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                    </Select>
                </Field>)}
            </div>
        </div>
    </div>;
}
