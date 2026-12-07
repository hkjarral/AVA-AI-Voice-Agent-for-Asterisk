import axios from 'axios';
import { useState, type ReactNode } from 'react';
import { Button } from '../../ui';
import { SecretInput } from '../../ui/SecretInput';
import ExternalSetupGuide from '../ExternalSetupGuide';
import type { BotStatus } from '../BotSetup';
import { checkTelegram, httpStatus, type TelegramCheck } from '../../../api/avaBotOnboarding';
import { useAdvanceWhenReady, useStillConnecting } from './hooks';
import { externalLink, Foot, Line, StepTitle } from './parts';

const telegramReady = (status: BotStatus | null) =>
    !!status?.enabled && status.channel_state === 'ready' && status.installation_epoch != null;

export default function StepCreateTelegram({status, saved, onBack, onNext, onRetryInstall, children}: {
    status: BotStatus | null; saved: (next: BotStatus) => void; onBack: () => void; onNext: () => void;
    onRetryInstall: () => void; children?: ReactNode;
}) {
    const [token, setToken] = useState('');
    const [checked, setChecked] = useState<{token: string; result: TelegramCheck | 'failed'} | null>(null);
    const [checking, setChecking] = useState(false);
    const [busy, setBusy] = useState(false);
    const [saveError, setSaveError] = useState('');
    const [since, setSince] = useState<number | null>(null);
    const ready = telegramReady(status);
    useAdvanceWhenReady(status ? ready : null, onNext);
    const late = useStillConnecting(ready ? null : since);

    async function check(value = token) {
        if (value.length < 20 || checked?.token === value) return;
        setChecking(true);
        try { setChecked({token: value, result: await checkTelegram(value)}); }
        catch { setChecked({token: value, result: 'failed'}); }
        finally { setChecking(false); }
    }
    async function connect(reconnect = false) {
        if (!status) return;
        setBusy(true); setSaveError('');
        try {
            const {data} = await axios.put<BotStatus>('/api/chat/bot', reconnect ? {expected: status.generation, reconnect: true}
                : {expected: status.generation, enabled: true, telegram_token: token});
            setToken(''); saved(data); setSince(Date.now());
        } catch (error) {
            setSaveError(httpStatus(error) === 422 ? 'Telegram did not accept this token. Copy the whole line from BotFather and paste it again.'
                : httpStatus(error) === 409 ? 'The bot settings changed in another window.' : 'AVA could not save the token.');
        } finally { setBusy(false); }
    }
    const result = checked?.token === token ? checked.result : null;
    const rejected = result !== null && result !== 'failed' && !result.ok && result.error !== 'unreachable';
    const unreachable = result === 'failed' || (result !== null && !result.ok && result.error === 'unreachable');
    const clear = () => { setToken(''); setChecked(null); setSaveError(''); };
    return <div>
        <StepTitle title="Create your Telegram bot" lead={<>In Telegram, open BotFather, send <b>/newbot</b>, pick a username ending in bot, then paste the token here.</>}/>
        <div className="mt-4 flex flex-wrap items-end gap-3" onBlur={() => void check()}>
            <a className={externalLink} href="https://t.me/BotFather" target="_blank" rel="noreferrer">Open BotFather</a>
            <div className="min-w-[16rem] flex-1"><SecretInput name="onboarding_telegram_token" label="Bot token" value={token}
                onChange={value => { setToken(value); setSaveError(''); }} placeholder="Paste the token from BotFather"
                tooltip="BotFather’s last message holds the token. AVA keeps it on this server."/></div>
        </div>
        {checking && <Line tone="wait">Checking with Telegram…</Line>}
        {result && result !== 'failed' && result.ok && !ready && <Line tone="ok">@{result.username || 'your bot'} is yours.</Line>}
        {rejected && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={clear}>Try again</Button>}>Telegram did not accept this token. Copy the whole line from BotFather and paste it again.</Line>}
        {unreachable && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => { setChecked(null); void check(); }}>Try again</Button>}>Could not reach Telegram from this server.</Line>}
        {saveError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={clear}>Try again</Button>}>{saveError}</Line>}
        {children}
        {ready ? <Line tone="ok">{status?.telegram_username ? '@' + status.telegram_username + ' is' : 'Telegram is'} connected and ready.</Line>
            : since !== null && (late ? <Line tone="err" action={<>
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => void connect(true)}>Retry</Button>
                {status?.channel_state === 'offline' && <Button size="sm" variant="secondary" onClick={onRetryInstall}>Retry optional installation</Button>}
            </>}>Still connecting.</Line> : <Line tone="wait">Connecting…</Line>)}
        <div className="mt-4"><ExternalSetupGuide optional title="Create and connect a Telegram bot"/></div>
        <Foot onBack={onBack}>
            {ready ? <Button onClick={onNext}>Continue</Button>
                : <Button loading={busy} disabled={!token || rejected || !status || (since !== null && !late && !token)} onClick={() => void connect()}>Connect</Button>}
        </Foot>
    </div>;
}
