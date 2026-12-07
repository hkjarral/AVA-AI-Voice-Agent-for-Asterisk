import ExternalSetupGuide from './ExternalSetupGuide';
import axios from 'axios';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import MyChatPanel from '../account/MyChatPanel';
import { Button, Field, Toggle } from '../ui';
import { SecretInput } from '../ui/SecretInput';

import type {NativeChannel, NativeStatus} from './NativeChannelSettings';

export type BotStatus = {
    removal?:'kept'|'erased'|'removing';
    channels?:Record<NativeChannel, NativeStatus>;
    installation_epoch: number | null; generation: number; enabled: boolean; telegram_token_set: boolean; license_key_set: boolean;
    install_id: string; core_version: string; telegram_username: string | null;
    channel_state: string; last_error: string | null; first_connected_at: number | null;
    exchange_count: number; my_exchange_count: number; my_test_exchange_count: number; activity_today: number; last_seen_at: number | null;
    license_state: string | null; days_remaining: number | null; warn: boolean;
    /** Group replies paused for all groups (guided-setup build); absent on older builds. */
    groups_paused?: boolean;
    /** Telegram name and description sync from Profile; absent on older builds. */
    telegram_name_sync?: 'ok' | 'failed' | string | null;
    telegram_name_sync_error?: string | null;
};

/** Polls `/api/chat/bot`; the guided setup polls faster (3 s) than the pages (15 s). */
export function useBotStatus(intervalMs = 15000) {
    const [status, setStatus] = useState<BotStatus | null>(null);
    const [error, setError] = useState('');
    const sequence = useRef(0);
    const refresh = useCallback(async () => {
        const n = ++sequence.current;
        try {
            const {data} = await axios.get<BotStatus>('/api/chat/bot');
            if (n === sequence.current) { setStatus(data); setError(''); }
        } catch {
            if (n === sequence.current) setError('AVA could not read the bot status. Check your Admin connection and refresh the status.');
        }
    }, []);
    useEffect(() => {
        void refresh();
        const timer = window.setInterval(() => void refresh(), intervalMs);
        return () => { sequence.current++; window.clearInterval(timer); };
    }, [refresh, intervalMs]);
    const saved = (data: BotStatus) => { sequence.current++; setStatus(data); setError(''); };
    return {status, error, refresh, saved};
}

export function TelegramSettings({status, saved}: {status: BotStatus; saved: (v: BotStatus) => void}) {
    const [token,setToken] = useState('');
    const [enabled,setEnabled] = useState(status.enabled);
    const [busy,setBusy] = useState(false);
    const [error,setError] = useState('');
    async function submit(reconnect = false) {
        setBusy(true); setError('');
        try {
            const payload = reconnect ? {expected:status.generation,reconnect:true} :
                {expected:status.generation, enabled, ...(token ? {telegram_token:token} : {})};
            const {data} = await axios.put<BotStatus>('/api/chat/bot',payload);
            setToken(''); saved(data);
        } catch (error) {
            const statusCode = axios.isAxiosError(error) ? error.response?.status : undefined;
            setError(statusCode === 422 ? 'AVA rejected the Telegram settings. Check the full token from BotFather and save again.' :
                statusCode === 409 ? 'Telegram settings changed while this form was open. Reload the page and review the current settings.' :
                'AVA could not confirm the change. Reload the page and check the saved Telegram settings before retrying.');
        }
        finally { setBusy(false); }
    }
    return <section aria-label="Telegram connection" className="space-y-4 rounded-lg border bg-card p-4">
        <h2 className="text-lg font-semibold">Telegram</h2>
        <p className="text-sm text-muted-foreground">Telegram stores messages sent through the bot.</p>
        <ExternalSetupGuide title="Create and connect a Telegram bot" expanded={!status.telegram_token_set}/>
        <SecretInput name="telegram_token" label="Telegram bot token" tooltip="The paired bot uses this token to connect to Telegram."
            value={token || (status.telegram_token_set ? {set:true} : '')} onChange={setToken}/>
        <Field label="Enable Telegram" help="The bot picks up saved changes on its next local status check.">
            <Toggle role="checkbox" aria-label="Enable Telegram" checked={enabled} onChange={e => setEnabled(e.target.checked)}/>
        </Field>
        {status.enabled && <p role="status">{status.installation_epoch != null && status.channel_state === 'ready'
            ? 'Telegram is ready. Open My Chat and select Create linking code.'
            : 'Wait for Telegram to show ready before creating a linking code. Check AVA Bot → Overview for the current connection status.'}</p>}
        {error && <p role="alert">{error}</p>}
        <Button disabled={busy || (enabled && !token && !status.telegram_token_set)} onClick={() => void submit()}>Save Telegram settings</Button>
        {status.enabled && <Button variant="secondary" className="ml-2" disabled={busy || !!token || !enabled} onClick={()=>void submit(true)}>Reconnect Telegram</Button>}
    </section>;
}

export function TestChat({status}: {status:BotStatus}) {
    if (!status.enabled || !status.telegram_username || status.channel_state !== 'ready') return null;
    return <div className="space-y-1">
        <a className="text-primary underline" href={'https://t.me/' + status.telegram_username + '?start=ava_test_calls'}
            target="_blank" rel="noreferrer">Test chat in Telegram</a>
        <p className="text-sm text-muted-foreground">Open your linked direct chat and press Start to receive today's call count.</p>
    </div>;
}

export default function BotSetup({compact = false, onExchange}: {compact?:boolean; onExchange?:(ready:boolean)=>void}) {
    const {user} = useAuth();
    const {status,error,refresh,saved} = useBotStatus();
    const baseline = useRef<{epoch:number; count:number} | null>(null);
    const complete = status?.installation_epoch != null && baseline.current?.epoch === status.installation_epoch
        && status.my_test_exchange_count > baseline.current.count;
    useEffect(() => {
        if (!status) return;
        if (status.installation_epoch != null && baseline.current?.epoch !== status.installation_epoch)
            baseline.current = {epoch:status.installation_epoch, count:status.my_test_exchange_count};
        onExchange?.(complete);
    }, [status,complete,onExchange]);
    return <div className="space-y-4">
        {error && <p role="alert">{error}</p>}
        {status && <>
            <TelegramSettings key={status.generation} status={status} saved={saved}/>
            {compact && <MyChatPanel named={user?.is_recovery === false} telegramOnly/>}
            <TestChat status={status}/>
            {compact && complete && <p role="status">Your Telegram reply was delivered.</p>}
        </>}
        <Button variant="secondary" onClick={() => void refresh()}>Refresh chat status</Button>
    </div>;
}
