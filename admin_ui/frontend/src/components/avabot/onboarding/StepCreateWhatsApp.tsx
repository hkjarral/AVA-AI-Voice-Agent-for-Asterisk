import axios from 'axios';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Field, TextInput, Toggle } from '../../ui';
import ExternalSetupGuide from '../ExternalSetupGuide';
import HelpTooltip from '../../ui/HelpTooltip';
import type { BotStatus } from '../BotSetup';
import { PairingImage } from '../NativeChannelSettings';
import { serviceProblem, useWhatsAppService } from '../whatsappService';
import type { WhatsAppMode } from './useOnboardingState';
import { Choice, Foot, Line, StepTitle } from './parts';
import { useAdvanceWhenReady } from './hooks';

const LINKED = 'WHATSAPP-BAILEYS';
const whatsappReady = (status: BotStatus | null) => {
    const whatsapp = status?.channels?.whatsapp;
    return !!whatsapp?.enabled && whatsapp.channel_state === 'ready' && whatsapp.installation_epoch != null;
};

export default function StepCreateWhatsApp({status, refresh, wamode, onMode, botName, onBack, onNext, onOpenChannels, children}: {
    status: BotStatus | null; refresh: () => void | Promise<void>; wamode: WhatsAppMode; onMode: (mode: WhatsAppMode) => void;
    botName: string; onBack: () => void; onNext: () => void; onOpenChannels: () => void; children?: ReactNode;
}) {
    const whatsapp = status?.channels?.whatsapp;
    const own = wamode === 'own';
    const [number, setNumber] = useState('');
    const [ack, setAck] = useState(false);
    const [requested, setRequested] = useState(false);
    const [saveError, setSaveError] = useState('');
    const saving = useRef(false);
    const {service, failed, missing, control} = useWhatsAppService();
    const ready = whatsappReady(status);
    useAdvanceWhenReady(status ? ready : null, onNext);
    const paired = !!whatsapp?.enabled && whatsapp.mode === LINKED && !!whatsapp.risk_acknowledged && (whatsapp.self_mode ?? false) === own;
    const digits = number.replace(/\D/g, '');
    const problem = serviceProblem(service);

    useEffect(() => {
        if (!requested || service?.state !== 'running' || !whatsapp || saving.current) return;
        saving.current = true;
        setSaveError('');
        axios.put('/api/chat/bot/channels/whatsapp', {expected: whatsapp.generation, enabled: true, mode: LINKED,
            sending_number: digits, risk_acknowledged: true, self_mode: own})
            .then(() => refresh())
            .catch(() => setSaveError('AVA could not save the WhatsApp number.'))
            .finally(() => { saving.current = false; setRequested(false); });
    }, [requested, service?.state, whatsapp, digits, own, refresh]);

    function start() {
        setRequested(true);
        if (service?.state !== 'running') void control('start');
    }
    const starting = requested && (!service || service.state === 'starting' || service.state === 'absent');
    if (missing === null && !failed) return <div><StepTitle title="Connect WhatsApp" lead="AVA speaks through a phone number."/><Line tone="wait">Checking this server…</Line></div>;
    if (missing) return <div>
        <StepTitle title="Connect WhatsApp" lead="AVA speaks through a phone number."/>
        <div className="mt-4 space-y-3 rounded-lg border bg-surface-1 p-4 text-sm">
            <p>Guided WhatsApp setup arrives in the next update.</p>
            <Button variant="secondary" onClick={onOpenChannels}>Set up under Channels → WhatsApp</Button>
        </div>
        {children}
        <Foot onBack={onBack}><Button disabled>Continue</Button></Foot>
    </div>;
    return <div>
        <StepTitle title="Connect WhatsApp" lead="AVA speaks through a phone number. Pick which one."/>
        <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-3">
            <Choice selected={wamode === 'dedicated'} title="A dedicated number" note="Recommended" onSelect={() => onMode('dedicated')}>
                A phone whose only job is AVA (a spare phone or a prepaid SIM, not a VoIP number).</Choice>
            <Choice selected={own} title="Your own number" onSelect={() => onMode('own')}>
                Your WhatsApp. AVA answers only in your chat with yourself and in groups you pick, signed with its name.</Choice>
            <Choice selected={wamode === 'cloud'} title="Business Cloud (advanced)" onSelect={() => onMode('cloud')}>
                Meta’s official API through an Evolution server you run.</Choice>
        </div>
        {wamode === 'cloud' ? <div className="mt-4 space-y-2 text-sm">
            <p className="text-muted-foreground">Via an Evolution server you run; not verified with a live Meta account. Set it up under Channels.</p>
            <Button variant="secondary" onClick={onOpenChannels}>Open the Channels tab</Button>
        </div> : <ol className="mt-4 space-y-4">
            <li className="rounded-lg border bg-surface-1 p-4">
                <p className="text-sm font-medium">1 · {own ? 'The number AVA will share' : 'The number AVA will use'}</p>
                <div className="mt-3 flex flex-wrap items-end gap-4">
                    <Field label="Phone number" help="Digits with the country code, as WhatsApp shows them. Stays on this server.">
                        <TextInput inputMode="tel" value={number} onChange={e => setNumber(e.target.value)} placeholder="+1 555 0100"/></Field>
                </div>
                <div className="mt-3 flex items-start gap-2 text-sm">
                    <Toggle role="checkbox" aria-label="I understand the WhatsApp risk" checked={ack} onChange={e => setAck(e.target.checked)}/>
                    <p>{own ? 'WhatsApp does not officially support this and may restrict the account, even at low volume. A restriction would affect this number.'
                        : 'I understand WhatsApp does not officially support this and may restrict the number.'}</p>
                    <HelpTooltip ariaLabel="Help for the WhatsApp risk" content="AVA pairs as a linked device, which WhatsApp does not officially support. Tick to confirm you accept that risk."/>
                </div>
                {own && <p className="mt-2 text-xs text-muted-foreground">AVA ignores every other chat on this phone. Messages still pass through the Evolution service on this server.</p>}
                <div className="mt-3"><Button disabled={!ack || digits.length < 8 || digits.length > 15 || requested || !whatsapp} onClick={start}>Start WhatsApp</Button></div>
                {starting && !problem && <Line tone="wait">Starting the WhatsApp service on this server · about 1–2 minutes the first time…</Line>}
                {problem && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void control('start')}>Try again</Button>}>{problem}</Line>}
                {failed && !problem && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void control('start')}>Try again</Button>}>AVA could not reach the WhatsApp service.</Line>}
                {saveError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={start}>Try again</Button>}>{saveError}</Line>}
            </li>
            <li className="rounded-lg border bg-surface-1 p-4">
                <p className="text-sm font-medium">2 · Scan once from that phone</p>
                <p className="text-xs text-muted-foreground">WhatsApp → Linked devices → Link a device → point the camera here. Keep this image private.</p>
                <div className="mt-3">{ready ? <Line tone="ok">Connected.{own ? ` Replies will start with ${botName || 'AVA'}:` : ''}</Line>
                    : paired ? <><PairingImage/><Line tone="wait">Waiting for the scan…</Line></>
                    : <p className="text-xs text-muted-foreground">The image appears after step 1.</p>}</div>
            </li>
        </ol>}
        {children}
        {wamode !== 'cloud' && <div className="mt-4"><ExternalSetupGuide optional title={own ? 'Use your own WhatsApp number' : 'Pair a dedicated WhatsApp number'}/></div>}
        <Foot onBack={onBack}><Button disabled={!ready || wamode === 'cloud'} onClick={onNext}>Continue</Button></Foot>
    </div>;
}
