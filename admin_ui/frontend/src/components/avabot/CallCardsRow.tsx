import { useEffect, useState } from 'react';
import { Button, Field, Select, Toggle } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { notify } from '../ui/notify';
import { ownLinks, setFeed, setFeedOptions, type CardField, type Channel, type ChatLink, type FeedLevel, type FeedOptions, type LinkFeed } from '../../api/avaBotOnboarding';

const LEVELS: [FeedLevel, string][] = [['every_call', 'Every call'], ['missed_failed', 'Only missed and failed'], ['digest_only', 'Digest only']];
const NAMES: Record<string, string> = {telegram: 'Telegram', slack: 'Slack', whatsapp: 'WhatsApp'};
const FIELDS: [CardField, string][] = [['time', 'Time'], ['caller_number', 'Caller number'], ['caller_name', 'Caller name'],
    ['called_number', 'Called number'], ['agent', 'Agent'], ['duration', 'Duration'], ['transfer_destination', 'Transfer destination'],
    ['outcome', 'Outcome'], ['summary', 'Summary'], ['tool_warning', 'Tool warning'], ['recording_link', 'Recording link']];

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
    const [options, setOptions] = useState<FeedOptions | null>(null);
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
            // One switch and one field choice apply to all of the person's chats; older builds report none.
            const first = known.map(saved).find(feed => feed?.card_fields);
            setOptions(first ? {announce_answered: first.announce_answered, card_fields: first.card_fields, separate_live_messages: first.separate_live_messages} : null);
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
    async function changeOptions(change: FeedOptions) {
        const targets = Object.keys(levels) as Channel[];
        setBusy(true);
        try {
            let data: FeedOptions = change;
            for (const channel of targets) data = {...change, ...await setFeedOptions(channel, change)};
            setOptions(old => ({...old,
                ...(data.announce_answered !== undefined && {announce_answered: data.announce_answered}),
                ...(data.card_fields && {card_fields: data.card_fields}),
                ...(data.separate_live_messages !== undefined && {separate_live_messages: data.separate_live_messages})}));
        } catch {
            notify('error', 'AVA could not change your call cards. This chat cannot receive call cards now; try again.');
        } finally { setBusy(false); }
    }
    function toggleField(field: CardField) {
        const chosen = options?.card_fields ?? [];
        const next = chosen.includes(field) ? chosen.filter(item => item !== field) : [...chosen, field];
        void changeOptions({card_fields: FIELDS.map(([value]) => value).filter(value => next.includes(value))});
    }
    const channels = [...new Set((links ?? []).map(link => link.channel))];
    const everyCall = Object.values(levels).includes('every_call');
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
            {options && <div className="space-y-2">
                <div className="flex items-center gap-2 text-sm">
                    <Toggle aria-label="Tell me when a call is answered" checked={options.announce_answered !== false}
                        disabled={busy || !everyCall} onChange={event => void changeOptions({announce_answered: event.target.checked})}/>
                    <span>Tell me when a call is answered</span>
                    <HelpTooltip ariaLabel="About answered calls" content="With Every call, one message per call shows it ringing, then AVA answering, then becomes the call card. Telegram and Slack update that message; WhatsApp gets only the card."/>
                </div>
                {channels.includes('whatsapp') && <div className="flex items-center gap-2 text-sm">
                    <Toggle aria-label="Separate WhatsApp messages" checked={options.separate_live_messages === true}
                        disabled={busy || !everyCall || options.announce_answered === false} onChange={event => void changeOptions({separate_live_messages: event.target.checked})}/>
                    <span>Separate WhatsApp messages</span>
                    <HelpTooltip ariaLabel="About separate WhatsApp messages" content="WhatsApp cannot update a sent message. On: ringing and answered arrive as their own messages before the card."/>
                </div>}
                <div className="flex items-center gap-1 text-sm">Card fields<HelpTooltip ariaLabel="About card fields"
                    content="Choose what your call cards and call lists show. Caller details need call content access. The outcome wording stays the same."/></div>
                <div role="group" aria-label="Card fields" className="flex flex-wrap gap-1">
                    {FIELDS.map(([value, label]) => {
                        const on = options.card_fields?.includes(value) ?? false;
                        return <Button key={value} size="sm" variant={on ? 'secondary' : 'ghost'} aria-pressed={on} disabled={busy}
                            className={on ? 'font-medium' : 'text-muted-foreground'} onClick={() => toggleField(value)}>{label}</Button>;
                    })}
                </div>
            </div>}
        </div>
    </div>;
}
