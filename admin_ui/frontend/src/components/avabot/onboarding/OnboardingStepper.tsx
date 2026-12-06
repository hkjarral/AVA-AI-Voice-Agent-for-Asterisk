import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Button } from '../../ui';
import { useAuth } from '../../../auth/AuthContext';
import { useBotStatus } from '../BotSetup';
import { detail, getSummary, httpStatus, ownLinks, reportStep, retryInstall, type Summary } from '../../../api/avaBotOnboarding';
import { useOnboardingState, type OnboardingState } from './useOnboardingState';
import StepModel from './StepModel';
import StepChannel, { InstallState } from './StepChannel';
import StepCreateTelegram from './StepCreateTelegram';
import StepCreateSlack from './StepCreateSlack';
import StepCreateWhatsApp from './StepCreateWhatsApp';
import StepLink from './StepLink';
import StepDone from './StepDone';

const CHIPS = ['How AVA thinks', 'Where you chat', 'Create your bot', 'Link your own chat', 'Done'];
type Props = {
    /** Named (non-recovery) account; read from the session when omitted. */
    named?: boolean;
    initialStep?: OnboardingState['step'];
    onFinish?: () => void;
    onOpenChannels?: () => void;
    /** Open the Profile tab while keeping the flow's step (it is stored for the browser session). */
    onOpenProfile?: () => void;
    /** Offer "Close setup": ends the flow without finishing it. */
    onClose?: () => void;
};

function WithSession(props: Props) {
    const {user} = useAuth();
    return <Stepper {...props} named={user?.is_recovery === false}/>;
}

export default function OnboardingStepper(props: Props) {
    return props.named === undefined ? <WithSession {...props}/> : <Stepper {...props} named={props.named}/>;
}

function Stepper({named, initialStep, onFinish, onOpenChannels, onOpenProfile, onClose}: Props & {named: boolean}) {
    const navigate = useNavigate();
    const {state, update, clear} = useOnboardingState(initialStep);
    const {status, error, saved, refresh} = useBotStatus(3000);
    const [summary, setSummary] = useState<Summary | null>(null);
    const installAsked = useRef(false);
    const [retryDetail, setRetryDetail] = useState<string | null>(null);
    const [retryConflict, setRetryConflict] = useState<string | null>(null);
    const top = useRef<HTMLElement>(null);
    const {step, channel} = state;

    const readSummary = useCallback(async () => {
        try { const data = await getSummary(); setSummary(data?.connection ? data : null); } catch { /* keep the last summary */ }
    }, []);
    const installing = summary?.connection?.status === 'installing' || summary?.agent?.status === 'installing';
    useEffect(() => {
        void readSummary();
        const timer = window.setInterval(() => void readSummary(), installing ? 5000 : 15000);
        return () => window.clearInterval(timer);
    }, [readSummary, installing]);

    useEffect(() => { reportStep(step, 'entered', step >= 3 ? channel : null); }, [step, channel]);
    const install = useCallback(async () => {
        // Conflicts can explain a recovery pause without claiming installation failed.
        setRetryConflict(null);
        try { await retryInstall(); setRetryDetail(null); }
        catch (error) {
            setRetryConflict(httpStatus(error) === 409 ? detail(error) ?? null : null);
            setRetryDetail(httpStatus(error) === 503 ? detail(error) ?? '' : null);
        }
        await Promise.allSettled([readSummary(), refresh()]);
    }, [readSummary, refresh]);
    useEffect(() => {
        // `installed` / `bot_reporting`: the bot already runs and only lacks a channel, so there is nothing to install.
        if (step < 2 || installAsked.current || summary?.connection?.status !== 'not_installed' || summary.connection.install_error || summary.connection.bot_reporting) return;
        installAsked.current = true;
        void install();
    }, [step, summary, install]);

    // A stored flow can outlive the server state (for example after a bot reset): never resume past what exists.
    const channelEpoch = channel === 'telegram' ? status?.installation_epoch : status?.channels?.[channel]?.installation_epoch;
    useEffect(() => {
        if (step < 4 || !status || !summary) return;
        // Step 3 creates the bot, so only linking and Done need an installed channel. A null epoch is authoritative;
        // "not installed" in the summary counts only when the status cannot say (a stale summary must not undo a fresh connect).
        if (channelEpoch === null || (channelEpoch === undefined && summary.connection?.status === 'not_installed')) update({step: 2});
    }, [step, status, summary, channelEpoch, update]);
    useEffect(() => {
        if (step !== 5) return;
        let live = true;
        ownLinks().then(rows => { if (live && !rows.some(row => row.channel === channel)) update({step: 4}); }).catch(() => undefined);
        return () => { live = false; };
    }, [step, channel, update]);

    const go = (next: OnboardingState['step']) => {
        if (next > step) reportStep(step, 'completed', step >= 2 ? channel : null);
        update({step: next});
        top.current?.scrollIntoView?.({block: 'start'});
    };
    const finish = () => {
        reportStep(5, 'completed', channel);
        clear();
        if (onFinish) onFinish(); else navigate('/ava-bot');
    };
    const openChannels = onOpenChannels ?? (() => navigate('/ava-bot#channels'));
    const openProfile = onOpenProfile ?? (() => navigate('/ava-bot#profile'));
    const preparing = <InstallState summary={summary} retryDetail={retryDetail} onRetry={() => void install()} onRefresh={() => void readSummary()}/>;
    const back = () => go((step - 1) as OnboardingState['step']);
    const next = () => go((step + 1) as OnboardingState['step']);

    return <section ref={top} aria-label="Set up AVA Bot" className="rounded-xl border bg-card p-5 md:p-6">
        {onClose && <div className="-mt-1 mb-2 flex justify-end"><Button size="sm" variant="ghost" onClick={() => { reportStep(step, 'abandoned', step >= 2 ? channel : null); clear(); onClose(); }}>Close setup</Button></div>}
        <ol aria-label="Setup steps" className="mb-5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
            {CHIPS.map((label, index) => {
                const number = index + 1;
                const tone = number < step ? 'text-success' : number === step ? 'border-brand-text bg-brand-muted text-brand-text' : 'text-muted-foreground';
                return <li key={label} aria-current={number === step ? 'step' : undefined} className={'rounded-full border px-2.5 py-1 ' + tone}>
                    {number < 5 ? number + ' ' : ''}{label}{number < step && <span className="sr-only"> (done)</span>}
                </li>;
            })}
        </ol>
        {retryConflict && <p role="status" className="mb-3 text-sm">{retryConflict}</p>}
        {error && step >= 3 && <p role="alert" className="mb-3 text-sm text-danger">{error}</p>}
        {step === 1 && <StepModel onDone={() => go(2)}/>}
        {step === 2 && <StepChannel channel={channel} onChannel={value => update({channel: value})} onBack={back} onNext={next}
            summary={summary} retryDetail={retryDetail} onRetry={() => void install()} onRefresh={() => void readSummary()}/>}
        {step === 3 && channel === 'telegram' && <StepCreateTelegram status={status} saved={saved} onBack={back} onNext={next} onRetryInstall={() => void install()}>{preparing}</StepCreateTelegram>}
        {step === 3 && channel === 'slack' && <StepCreateSlack status={status} refresh={refresh} onBack={back} onNext={next} onRetryInstall={() => void install()}>{preparing}</StepCreateSlack>}
        {step === 3 && channel === 'whatsapp' && <StepCreateWhatsApp status={status} refresh={refresh} wamode={state.wamode} onMode={wamode => update({wamode})}
            botName={state.botName} onBack={back} onNext={next} onOpenChannels={openChannels}>{preparing}</StepCreateWhatsApp>}
        {step === 4 && <StepLink channel={channel} wamode={state.wamode} status={status} named={named} botName={state.botName} bizName={state.bizName} language={state.language}
            onNames={update} onBack={back} onNext={next} onOpenProfile={openProfile}/>}
        {step === 5 && <StepDone channel={channel} botName={state.botName} bizName={state.bizName} language={state.language} summary={summary} onFinish={finish} onOpenProfile={openProfile}
            onRetryInstall={() => void install()} onRefresh={() => void readSummary()}/>}
    </section>;
}
