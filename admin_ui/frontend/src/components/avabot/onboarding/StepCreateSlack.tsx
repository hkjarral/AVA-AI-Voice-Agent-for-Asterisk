import axios from 'axios';
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Button } from '../../ui';
import { SecretInput } from '../../ui/SecretInput';
import ExternalSetupGuide from '../ExternalSetupGuide';
import type { BotStatus } from '../BotSetup';
import { copyTextToClipboard } from '../../../utils/clipboard';
import { httpStatus, slackManifest } from '../../../api/avaBotOnboarding';
import { useAdvanceWhenReady, useStillConnecting } from './hooks';
import { externalLink, Foot, Line, StepTitle } from './parts';

const slackReady = (status: BotStatus | null) => {
    const slack = status?.channels?.slack;
    return !!slack?.enabled && slack.channel_state === 'ready' && slack.installation_epoch != null;
};

export default function StepCreateSlack({status, refresh, onBack, onNext, onRetryInstall, children}: {
    status: BotStatus | null; refresh: () => void | Promise<void>; onBack: () => void; onNext: () => void;
    onRetryInstall: () => void; children?: ReactNode;
}) {
    const slack = status?.channels?.slack;
    const [manifest, setManifest] = useState<string | null>(null);
    const [manifestFailed, setManifestFailed] = useState(false);
    const [copied, setCopied] = useState('');
    const [appToken, setAppToken] = useState('');
    const [botToken, setBotToken] = useState('');
    const [busy, setBusy] = useState(false);
    const [saveError, setSaveError] = useState('');
    const [since, setSince] = useState<number | null>(null);
    const ready = slackReady(status);
    useAdvanceWhenReady(status ? ready : null, onNext);
    const late = useStillConnecting(ready ? null : since);

    const loadManifest = useCallback(async () => {
        setManifestFailed(false);
        try { const data = await slackManifest(); setManifest(JSON.stringify(data.manifest, null, 2)); }
        catch { setManifestFailed(true); }
    }, []);
    useEffect(() => { void loadManifest(); }, [loadManifest]);

    async function copy() { if (manifest) setCopied(await copyTextToClipboard(manifest) ? 'Manifest copied.' : 'Copy did not work; use Download manifest.'); }
    function download() {
        if (!manifest) return;
        const url = URL.createObjectURL(new Blob([manifest], {type: 'application/json'}));
        const link = Object.assign(document.createElement('a'), {href: url, download: 'ava-slack-manifest.json'});
        link.click(); URL.revokeObjectURL(url);
    }
    async function connect(reconnect = false) {
        if (!slack) return;
        setBusy(true); setSaveError('');
        try {
            await axios.put('/api/chat/bot/channels/slack', reconnect ? {expected: slack.generation, enabled: true}
                : {expected: slack.generation, enabled: true, app_token: appToken.trim(), bot_token: botToken.trim()});
            setAppToken(''); setBotToken(''); setSince(Date.now()); await refresh();
        } catch (error) {
            setSaveError(httpStatus(error) === 422 ? 'Slack did not accept these tokens. Copy both from the app you just created.' : 'AVA could not save the Slack tokens.');
        } finally { setBusy(false); }
    }
    const lastError = slack?.last_error ?? status?.last_error ?? '';
    const mismatch = slack?.identity === 'mismatch' || /identity_mismatch/.test(lastError);
    const scopes = /required_scopes/.test(lastError);
    const badPrefix = (appToken && !appToken.trim().startsWith('xapp-')) || (botToken && !botToken.trim().startsWith('xoxb-'));
    const clear = () => { setAppToken(''); setBotToken(''); setSaveError(''); setSince(null); };
    return <div>
        <StepTitle title="Add AVA to your Slack workspace" lead="AVA prepared the app. Create it in Slack, then paste its two tokens here."/>
        <ol className="mt-4 space-y-4">
            <li className="rounded-lg border bg-surface-1 p-4">
                <p className="text-sm font-medium">1 · Create the app from AVA’s manifest</p>
                <p className="text-xs text-muted-foreground">At api.slack.com/apps choose Create New App → From a manifest, paste, Create, then Install to workspace.</p>
                <div className="mt-3 flex flex-wrap gap-2">
                    <a className={externalLink} href="https://api.slack.com/apps?new_app=1" target="_blank" rel="noreferrer">Open Slack apps</a>
                    <Button variant="secondary" disabled={!manifest} onClick={() => void copy()}>Copy manifest</Button>
                    <Button variant="ghost" disabled={!manifest} onClick={download}>Download manifest</Button>
                </div>
                {copied && <p role="status" className="mt-2 text-xs">{copied}</p>}
                {manifestFailed && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void loadManifest()}>Try again</Button>}>AVA could not prepare the Slack app.</Line>}
            </li>
            <li className="rounded-lg border bg-surface-1 p-4">
                <p className="text-sm font-medium">2 · Paste the two tokens Slack shows you</p>
                <p className="text-xs text-muted-foreground">App-level token (connections:write) from Basic Information, bot token from OAuth &amp; Permissions.</p>
                <div className="mt-3 flex flex-wrap gap-3">
                    <div className="min-w-[14rem] flex-1"><SecretInput name="onboarding_slack_app_token" label="App-level token" value={appToken} onChange={setAppToken}
                        placeholder="xapp-…" tooltip="Starts with xapp-. AVA keeps it on this server."/></div>
                    <div className="min-w-[14rem] flex-1"><SecretInput name="onboarding_slack_bot_token" label="Bot token" value={botToken} onChange={setBotToken}
                        placeholder="xoxb-…" tooltip="Starts with xoxb-. AVA reads the workspace and app from it."/></div>
                </div>
                {badPrefix && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={clear}>Clear</Button>}>The app-level token starts with xapp- and the bot token with xoxb-.</Line>}
            </li>
        </ol>
        {saveError && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={clear}>Try again</Button>}>{saveError}</Line>}
        {mismatch && !ready && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={clear}>Try again</Button>}>These tokens belong to different apps. Copy both from the app you just created.</Line>}
        {scopes && !ready && <Line tone="err" action={<Button size="sm" variant="secondary" onClick={() => void copy()}>Copy manifest</Button>}>The Slack app is missing permissions. Reinstall the app from the manifest.</Line>}
        {children}
        {ready ? <Line tone="ok">Slack is connected and ready.</Line> : since !== null && !mismatch && !scopes && (late
            ? <Line tone="err" action={<>
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => void connect(true)}>Retry</Button>
                {status?.channel_state === 'offline' && <Button size="sm" variant="secondary" onClick={onRetryInstall}>Retry optional installation</Button>}
            </>}>Still connecting.</Line> : <Line tone="wait">Connecting…</Line>)}
        <div className="mt-4"><ExternalSetupGuide optional title="Connect a Slack workspace"/></div>
        <Foot onBack={onBack}>
            {ready ? <Button onClick={onNext}>Continue</Button>
                : <Button loading={busy} disabled={!slack || !appToken.trim() || !botToken.trim() || !!badPrefix} onClick={() => void connect()}>Connect</Button>}
        </Foot>
    </div>;
}
