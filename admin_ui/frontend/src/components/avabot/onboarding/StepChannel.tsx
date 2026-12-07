import { Button } from '../../ui';
import type { Channel, Summary } from '../../../api/avaBotOnboarding';
import HostNetworkCause from '../HostNetworkCause';
import { Choice, Foot, Line, StepTitle } from './parts';

const CARDS: [Channel, string, string, string?][] = [
    ['telegram', 'Telegram', 'Fastest · about 2 minutes with a free bot from BotFather', 'Recommended'],
    ['slack', 'Slack', 'Your workspace · about 10 minutes'],
    ['whatsapp', 'WhatsApp', 'Your phone · about 10 minutes'],
];

/** Install state lines shared by steps 2 and 3. */
export function InstallState({summary, onRetry, onRefresh, retryDetail}: {summary: Summary | null; onRetry: () => void; onRefresh: () => void;
    /** Plain-text reason from a failed install retry. */
    retryDetail?: string | null}) {
    const connection = summary?.connection;
    const detail = connection?.install_error_detail || retryDetail || null;
    if (connection?.install_error === 'disabled') return <Line tone="err" action={<Button size="sm" variant="secondary" onClick={onRefresh}>Check again</Button>}>
        The chat service is turned off on this server (AVA_BOT_ENABLED). Ask the person who runs this server to turn it on.</Line>;
    if (connection?.install_error === 'failed' || retryDetail != null) return <>
        <Line tone="err" action={<Button size="sm" variant="secondary" onClick={onRetry}>Try again</Button>}>
            The chat service could not be installed.{detail && <span className="block">{detail}</span>}</Line>
        <HostNetworkCause profile="ava-bot" onFixed={onRefresh}/>
    </>;
    if (connection?.status === 'installing') return <Line tone="wait">Preparing the chat service…</Line>;
    return null;
}

export default function StepChannel({channel, onChannel, onBack, onNext, summary, onRetry, onRefresh, retryDetail}: {
    channel: Channel; onChannel: (channel: Channel) => void; onBack: () => void; onNext: () => void;
    summary: Summary | null; onRetry: () => void; onRefresh: () => void; retryDetail?: string | null;
}) {
    const disabled = summary?.connection?.install_error === 'disabled';
    return <div>
        <StepTitle title="Where should AVA reach you?" lead="An assistant for this system that works while you are away. Pick the chat app you already use."/>
        <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-3">
            {CARDS.map(([id, title, sub, note]) => <Choice key={id} selected={channel === id} title={title} note={note} onSelect={() => onChannel(id)}>{sub}</Choice>)}
        </div>
        <InstallState summary={summary} retryDetail={retryDetail} onRetry={onRetry} onRefresh={onRefresh}/>
        <Foot onBack={onBack}><Button disabled={disabled} onClick={onNext}>Continue</Button></Foot>
    </div>;
}
