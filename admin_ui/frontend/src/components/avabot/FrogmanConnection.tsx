import axios from 'axios';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useSettingsForm } from '../../hooks/useSettingsForm';
import { Button, TextArea, TextInput, Toggle } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { SecretInput } from '../ui/SecretInput';
import { SaveBar } from '../ui/SaveBar';

const api = '/api/frogman';
type Settings = { version: number; enabled: boolean; origin: string; token_set: boolean; trusted_ca_set: boolean; ca_supported: boolean };
const groupLabels = {
    inventory_counts: 'Configuration counts',
    extension_directory: 'Extension directory',
    trunk_directory: 'Trunk directory',
    ring_groups: 'Ring groups',
    modules: 'FreePBX modules',
};
type Group = {
    id: keyof typeof groupLabels;
    tool_count: number;
    enabled: boolean;
    requires_root: boolean | null;
};
type Check = {
    state: string;
    settings_version: number | null;
    tested_version: string;
    version: string | null;
    catalog_tool_count: number | null;
    enabled_tool_count: number;
    groups: Group[];
};
const versionPattern = /^[0-9]{1,3}(?:\.[0-9]{1,3}){1,3}$/;
function settings(value: unknown): Settings {
    const row = value as Settings;
    if (
        !row ||
        !Number.isSafeInteger(row.version) ||
        row.version < 1 ||
        typeof row.enabled !== 'boolean' ||
        typeof row.token_set !== 'boolean' ||
        (row.trusted_ca_set !== undefined && typeof row.trusted_ca_set !== 'boolean') ||
        typeof row.origin !== 'string' ||
        row.origin.length > 512 ||
        (row.origin !== '' && !origin(row.origin))
    )
        throw new Error('AVA could not verify the saved connection. Reload connection settings.');
    // Copy public fields only: never retain an unexpected response credential.
    return {
        version: row.version,
        enabled: row.enabled,
        origin: row.origin,
        token_set: row.token_set,
        trusted_ca_set: row.trusted_ca_set === true,
        ca_supported: typeof row.trusted_ca_set === 'boolean',
    };
}
function origin(value: string) {
    try {
        const url = new URL(value);
        return url.protocol === 'https:' &&
            !url.username &&
            !url.password &&
            !url.search &&
            !url.hash &&
            url.pathname === '/'
            ? url.origin
            : null;
    } catch {
        return null;
    }
}
function checked(value: unknown): Check {
    const row = value as Check & {
        tool_offering: unknown;
        enabled: unknown;
        configured: unknown;
        token_set: unknown;
    };
    if (
        !row ||
        typeof row.state !== 'string' ||
        !versionPattern.test(row.tested_version) ||
        (row.version !== null &&
            (typeof row.version !== 'string' || !versionPattern.test(row.version))) ||
        (row.catalog_tool_count !== null &&
            (!Number.isSafeInteger(row.catalog_tool_count) ||
                row.catalog_tool_count < 1 ||
                row.catalog_tool_count > 500)) ||
        (row.settings_version !== null &&
            (!Number.isSafeInteger(row.settings_version) || row.settings_version < 1)) ||
        (row.state === 'catalog_verified' &&
            (row.catalog_tool_count === null ||
                row.version !== row.tested_version ||
                row.enabled !== true ||
                row.configured !== true ||
                row.token_set !== true)) ||
        !Number.isSafeInteger(row.enabled_tool_count) ||
        row.enabled_tool_count < 0 ||
        row.enabled_tool_count > 500 ||
        !Array.isArray(row.groups) ||
        row.groups.length > 5 ||
        row.groups.some(
            group =>
                !group ||
                !Object.prototype.hasOwnProperty.call(groupLabels, group.id) ||
                !Number.isSafeInteger(group.tool_count) ||
                group.tool_count < 1 ||
                group.tool_count > 500 ||
                typeof group.enabled !== 'boolean' ||
                (group.requires_root !== null && typeof group.requires_root !== 'boolean')
        ) ||
        new Set(row.groups.map(group => group.id)).size !== row.groups.length ||
        (row.catalog_tool_count !== null && row.enabled_tool_count > row.catalog_tool_count) ||
        row.enabled_tool_count > row.groups.reduce((sum, group) => sum + (group.enabled ? group.tool_count : 0), 0) ||
        (row.state !== 'catalog_verified' && row.enabled_tool_count !== 0)
    )
        throw new Error(
            'AVA could not verify this connection result. Reload connection settings and test again.'
        );
    return {
        state: row.state,
        settings_version: row.settings_version,
        tested_version: row.tested_version,
        version: row.version,
        catalog_tool_count: row.catalog_tool_count,
        enabled_tool_count: row.enabled_tool_count,
        groups: row.groups.map(group => ({
            id: group.id,
            tool_count: group.tool_count,
            enabled: group.enabled,
            requires_root: group.requires_root,
        })),
    };
}
function guidance(state: string, version: string | null) {
    const rows: Record<string, {message: string; steps: string[]}> = {
        certificate_untrusted: {message: 'The PBX certificate is not trusted.', steps: [
            'In FreePBX, open Admin → Certificate Management. Ask the PBX administrator to download the public CA certificate used for HTTPS, or its self-signed certificate. Do not download a private key.',
            'Verify the certificate’s SHA-256 fingerprint with that administrator through a trusted separate channel, and confirm that the HTTPS hostname matches.',
            'Paste the public PEM certificate below, save and select Test connection. Never turn certificate verification off.',
        ]},
        authentication_failed: {message: "Frogman rejected AVA's access token.", steps: [
            'Ask the PBX administrator to create a new dedicated read-level remote token in Frogman.',
            'Choose Replace for the token on this card, paste the new token and save.',
            'Select Test connection. Keep the token out of chat and shared Environment settings.',
        ]},
        untested_version: {message: `FreePBX access is paused: installed Frogman ${version || 'version unknown'} has not been tested with AVA.`, steps: [
            'Ask the PBX administrator to check the installed version. AVA was tested with Frogman 2.9.2.',
            'Use that tested release or wait for an AVA update that supports your version, then select Test connection again.',
        ]},
        unavailable: {message: 'AVA could not reach Frogman.', steps: [
            'Check the HTTPS address and ask the PBX administrator to confirm the PBX is running and reachable from the AVA server.',
            'Have the administrator check HTTPS access to Frogman, then select Test connection again.',
        ]},
        invalid_catalog: {message: 'Frogman returned an unexpected tool list.', steps: [
            'Ask the PBX administrator to verify Frogman 2.9.2 and the direct HTTPS address.',
            'Have them check that a proxy or login page is not replacing the module’s reply, then test again after repair.',
        ]},
        response_too_large: {message: 'Frogman returned too much data.', steps: [
            'Ask the PBX administrator to inspect the module and any proxy for an unexpectedly large reply.',
            'Keep AVA’s size limits in place. Test again after the response is corrected.',
        ]},
        redirect_refused: {message: 'The PBX address redirected to another address.', steps: [
            'Ask the PBX administrator for the final direct HTTPS address and its public certificate.',
            'Save the corrected address with a fresh token, then test again. AVA does not follow redirects.',
        ]},
        configuration_changed: {message: 'The saved connection changed during the check.', steps: [
            'Select Reload connection settings and review the address and saved token/certificate indicators.',
            'Select Test connection again for those saved settings.',
        ]},
        private_storage_required: {message: 'AVA’s private connection storage is unavailable.', steps: [
            'Ask the installation administrator to check the private Admin volume and its access permissions.',
            'Reload connection settings after repair. Re-enter a token only if it is not saved.',
        ]},
        not_configured: {message: 'The connection is not configured.', steps: [
            'Enter the PBX HTTPS address and a dedicated read-level remote token from your PBX administrator.',
            'Save, enable connection checks and select Test connection.',
        ]},
        disabled: {message: 'Connection checks are off.', steps: [
            'Review the saved address, token and certificate choice.',
            'Enable connection checks, save and select Test connection when you are ready.',
        ]},
        busy: {message: 'Another connection check is running.', steps: [
            'Wait for the current check to finish.',
            'Select Test connection again. Do not repeatedly save or replace a token.',
        ]},
    };
    if (state === 'catalog_verified') return {message: 'Connected to Frogman. Choose the information AVA can read below.', steps: []};
    return rows[state] || {message: 'AVA could not confirm the connection.', steps: [
        'Reload connection settings and check the saved address with your PBX administrator.',
        'Select Test connection again after any repair. No tool access is assumed.',
    ]};
}

function validCA(value: string) {
    if (!value) return true;
    return new TextEncoder().encode(value).length <= 65536 && !value.includes('PRIVATE KEY') &&
        (value.match(/-----BEGIN CERTIFICATE-----/g) || []).length >= 1 &&
        (value.match(/-----BEGIN CERTIFICATE-----/g) || []).length <= 8 &&
        (value.match(/-----BEGIN CERTIFICATE-----/g) || []).length === (value.match(/-----END CERTIFICATE-----/g) || []).length;
}

export default function FrogmanConnection({
    canManage,
    onConnectionChange,
    groupPanel,
}: {
    canManage: boolean;
    onConnectionChange?: (version: number | null) => void;
    groupPanel?: ReactNode;
}) {
    const [token, setToken] = useState('');
    const [remove, setRemove] = useState(false);
    const [caPem, setCaPem] = useState('');
    const [removeCA, setRemoveCA] = useState(false);
    const [needsReload, setNeedsReload] = useState(false);
    const [testing, setTesting] = useState(false);
    const [check, setCheck] = useState<Check | null>(null);
    const [testError, setTestError] = useState('');
    const accepted = useRef<Settings | null>(null);
    const pending = useRef<AbortController | null>(null);
    useEffect(() => () => pending.current?.abort(), []);
    const form = useSettingsForm<Settings>({
        load: async () => {
            setNeedsReload(true);
            setCheck(null);
            setTestError('');
            setToken('');
            setRemove(false);
            setCaPem('');
            setRemoveCA(false);
            let value: Settings;
            try {
                value = settings((await axios.get(api + '/settings')).data);
            } catch {
                throw new Error('Could not read the saved connection. Reload connection settings.');
            }
            accepted.current = value;
            setNeedsReload(false);
            return value;
        },
        uncommitted: !!token || remove || !!caPem || removeCA,
        preparing: testing,
        canSave: value =>
            canManage &&
            !needsReload &&
            !testing && validCA(caPem) &&
            (!value.origin || !!origin(value.origin)) &&
            (!value.enabled ||
                (!!origin(value.origin) && (!!token || (value.token_set && !remove)))) &&
            (!value.token_set ||
                origin(value.origin) === origin(accepted.current?.origin || '') ||
                !!token ||
                (remove && !value.enabled)),
        save: async value => {
            const replacement = token;
            const replacementCA = caPem;
            setToken('');
            setCaPem('');
            setCheck(null);
            setTestError('');
            try {
                const body = {
                    expected: value.version,
                    enabled: value.enabled,
                    origin: value.origin.trim(),
                    ...(replacement ? { token: replacement } : remove ? { token: null } : {}),
                    ...(replacementCA ? { trusted_ca_pem: replacementCA } : removeCA ? { trusted_ca_pem: null } : {}),
                };
                accepted.current = settings((await axios.put(api + '/settings', body)).data);
                setRemove(false);
                setRemoveCA(false);
            } catch (failure) {
                if (axios.isAxiosError(failure) && failure.response?.status === 400 &&
                    failure.response.data?.detail?.code === 'invalid_certificate') {
                    throw new Error('This is not a certificate AVA can read. Copy only the lines from BEGIN CERTIFICATE to END CERTIFICATE.');
                }
                setNeedsReload(true);
                throw new Error(
                    'AVA could not confirm the saved connection. 1. Reload connection settings and review the saved address and token/certificate indicators. 2. Re-enter a replacement only if still needed, then save and test again.'
                );
            }
        },
        acceptedValue: value => accepted.current ?? value,
    });
    const value = form.value;
    const dirty = form.dirty || !!token || remove || !!caPem || removeCA;
    const changedOrigin =
        !!value?.token_set && origin(value.origin) !== origin(form.savedValue?.origin || '');
    const disabled = form.loading || form.saving || testing || needsReload;
    const canSave =
        canManage &&
        !disabled && validCA(caPem) &&
        !!value &&
        (!value.origin || !!origin(value.origin)) &&
        (!value.enabled || (!!origin(value.origin) && (!!token || (value.token_set && !remove)))) &&
        (!changedOrigin || !!token || (remove && !value.enabled));
    function change(next: Partial<Settings>) {
        setCheck(null);
        setTestError('');
        form.setValue(old => ({ ...old, ...next }));
    }
    useEffect(() => {
        onConnectionChange?.(!dirty && !disabled ? (value?.version ?? null) : null);
    }, [dirty, disabled, value?.version, onConnectionChange]);
    async function test() {
        if (!canManage || disabled || dirty || !value?.enabled || !value.token_set) return;
        const controller = new AbortController();
        pending.current = controller;
        setTesting(true);
        setCheck(null);
        setTestError('');
        try {
            const result = checked(
                (await axios.post(api + '/discover', {}, { signal: controller.signal })).data
            );
            if (controller.signal.aborted) return;
            if (result.settings_version !== value.version) {
                setNeedsReload(true);
                throw new Error();
            }
            setCheck(result);
            if (result.state === 'configuration_changed') setNeedsReload(true);
        } catch {
            if (!controller.signal.aborted)
                setTestError(
                    'AVA could not verify the connection result. 1. Reload connection settings. 2. Ask the PBX administrator to check the address, certificate and token. 3. Test again after repair.'
                );
        } finally {
            if (!controller.signal.aborted) setTesting(false);
        }
    }
    return (
        <section
            id="frogman"
            aria-labelledby="frogman-title"
            className="space-y-3 rounded-lg border bg-card p-4"
        >
            <div className="flex items-center gap-2">
                <h2 id="frogman-title" className="text-lg font-semibold">
                    Unlock full FreePBX control (optional)
                </h2>
                <HelpTooltip
                    ariaLabel="About the optional Frogman connector"
                    content="Connect AVA to the optional Frogman module on FreePBX. Choose which information AVA may read. This connection does not change your PBX; AVA works without it."
                />
            </div>
            <p className="text-sm">Optional. Your PBX administrator installs Frogman 2.9.2; AVA connects with a dedicated read-level token.</p>
            <details className="text-sm">
                <summary className="cursor-pointer font-medium">How to get the address and token</summary>
                <div className="mt-2 space-y-2">
                    <p>
                        AVA never installs Frogman. Your PBX administrator installs it separately on FreePBX
                        17. This optional connection starts off; existing Asterisk checks and chat features
                        work without it.
                    </p>
                    <p>
                        Use a dedicated read-level token. After a successful test, choose the read groups
                        below and save. Other Frogman tools stay unavailable; PBX changes remain manual.
                    </p>
                    <ol className="list-decimal space-y-1 pl-5">
                        <li>
                            Ask your PBX administrator to install Frogman 2.9.2, the release tested with AVA.
                        </li>
                        <li>
                            Obtain the direct PBX HTTPS address and a dedicated read-level remote token.
                            If the PBX uses a private or self-signed certificate, obtain and verify its
                            public certificate using the steps below. Never share the token in chat.
                        </li>
                        <li>
                            Save the address and token below, enable connection checks, save, then select
                            Test connection. No check runs automatically.
                        </li>
                    </ol>
                </div>
            </details>
            {canManage && value?.ca_supported && <details className="text-sm">
                <summary className="cursor-pointer font-medium">Using a private or self-signed PBX certificate</summary>
                <ol className="mt-2 list-decimal space-y-1 pl-5">
                    {guidance('certificate_untrusted', null).steps.map(step => <li key={step}>{step}</li>)}
                </ol>
            </details>}
            {form.loading && <p role="status">Loading private connection settings…</p>}
            {!!form.error && !value && (
                <p role="alert">
                    Could not read the connection settings. Ask your installation administrator to check
                    your account access and AVA’s private settings storage, then reload.
                </p>
            )}
            {value && (
                <>
                    {canManage ? (
                        <fieldset disabled={disabled} className="min-w-0 space-y-3">
                            <div className="flex items-center gap-1"><label className="flex items-center gap-2">
                                <Toggle
                                    checked={value.enabled}
                                    onChange={event => change({ enabled: event.target.checked })}
                                />{' '}
                                Enable Frogman connection checks
                            </label><HelpTooltip content="Allow AVA to run the configured read-only connection checks."/></div>
                            <div className="flex items-center gap-1"><label className="block text-sm">
                                PBX HTTPS origin
                                <TextInput
                                    value={value.origin}
                                    maxLength={512}
                                    placeholder="https://pbx.example.invalid"
                                    autoComplete="off"
                                    onChange={event => change({ origin: event.target.value })}
                                />
                            </label><HelpTooltip content="Enter the PBX HTTPS server name and optional port, without a login or page path. A trusted certificate is required."/></div>
                            <p className="text-sm">
                                Enter only https:// followed by the server name and optional port, without a login or page path. AVA requires a trusted certificate and does not follow redirects.
                            </p>
                            <SecretInput
                                name="frogman_token"
                                label="Dedicated read-level token"
                                value={token || (value.token_set && !remove ? { set: true } : '')}
                                onChange={next => {
                                    setToken(next);
                                    setRemove(false);
                                    setCheck(null);
                                }}
                                tooltip="AVA saves the token privately and never shows it again. Leave it unchanged for the same PBX address, or choose Replace. A changed address requires a fresh, different token."
                            />
                            {value.ca_supported ? <div className="min-w-0 space-y-2">
                                <p className="text-sm">{value.trusted_ca_set && !removeCA ? 'Private CA certificate saved' : 'Using system trusted certificates'}</p>
                                <div className="flex items-center gap-1"><label className="block text-sm">
                                    Trusted CA certificate (PEM)
                                    <TextArea aria-label="Trusted CA certificate (PEM)" name="frogman_ca" value={caPem}
                                        maxLength={65536} rows={4} autoComplete="off" spellCheck={false}
                                        placeholder="-----BEGIN CERTIFICATE-----"
                                        onChange={event => {setCaPem(event.target.value);setRemoveCA(false);setCheck(null);setTestError('');}}/>
                                </label><HelpTooltip content="Optional public CA certificates for this PBX. Never paste a private key; leave empty to keep the saved choice."/></div>
                                <p className="text-sm">Optional: paste only public certificates, never a private key. Leave this empty to keep the saved choice. Up to 8 certificates, 64 KiB total.</p>
                                {caPem && !validCA(caPem) && <p role="alert">Use a public PEM certificate with matching BEGIN/END CERTIFICATE lines, at most 8 certificates and 64 KiB. Never paste a private key.</p>}
                                {value.trusted_ca_set && <Button variant="secondary" onClick={()=>{setRemoveCA(true);setCaPem('');setCheck(null);}}>Use system trusted certificates</Button>}
                                {removeCA && <p className="text-sm">Saving will remove the private CA certificate and use system trusted certificates.</p>}
                            </div> : <p className="text-sm">Update Core to save a private CA certificate, or ask the PBX administrator to use a publicly trusted certificate.</p>}
                            {value.token_set && !value.enabled && (
                                <Button
                                    variant="secondary"
                                    onClick={() => {
                                        setRemove(true);
                                        setToken('');
                                        setCheck(null);
                                    }}
                                >
                                    Remove saved token
                                </Button>
                            )}
                            {remove && (
                                <p>
                                    Token will be removed when you save. Keep connection checks off.
                                </p>
                            )}
                            {changedOrigin && (
                                <p>
                                    Changing the PBX address clears its saved CA certificate unless you paste the certificate for the new address. Enter a fresh, different token, or remove
                                    the saved token while checks are off.
                                </p>
                            )}
                        </fieldset>
                    ) : (
                        <div className="space-y-1">
                            <p>Connection checks: {value.enabled ? 'On' : 'Off'}</p>
                            <p>PBX HTTPS origin: {value.origin || 'Not configured'}</p>
                            <p>{value.token_set ? 'Token saved in Core' : 'No token saved'}</p>
                            {value.ca_supported && <p>{value.trusted_ca_set ? 'Private CA certificate saved' : 'Using system trusted certificates'}</p>}
                            <p>
                                A current administrator with configuration approval permission can
                                change or test this connection.
                            </p>
                        </div>
                    )}
                    {canManage && (
                        <SaveBar
                            dirty={dirty}
                            saving={form.saving}
                            disabled={!canSave}
                            error={form.error}
                            lastResult={form.lastResult}
                            applyHint="Applies immediately"
                            onSave={() => void form.save()}
                            onReset={() => {
                                setToken('');
                                setRemove(false);
                                setCaPem('');
                                setRemoveCA(false);
                                setCheck(null);
                                form.reset();
                            }}
                        />
                    )}
                    {canManage && (
                        <Button
                            variant="secondary"
                            disabled={disabled || dirty || !value.enabled || !value.token_set}
                            onClick={() => void test()}
                        >
                            {testing ? 'Checking connection…' : 'Test connection'}
                        </Button>
                    )}
                    {!check && (
                        <p className="text-sm">
                            {value.enabled
                                ? 'Select Test connection to check these saved settings.'
                                : 'Connection checks are off.'}
                        </p>
                    )}
                </>
            )}
            {testError && <p role="alert">{testError}</p>}
            {check && (
                <div data-testid="frogman-check-result" className="space-y-1" role="status">
                    <p>{guidance(check.state, check.version).message}</p>
                    {guidance(check.state, check.version).steps.length > 0 && <ol aria-label="Connection recovery steps" className="list-decimal space-y-1 pl-5 text-sm">
                        {guidance(check.state, check.version).steps.map(step => <li key={step}>{step}</li>)}
                    </ol>}
                    <p>
                        Tested Frogman version: {check.tested_version} · Reported version:{' '}
                        {check.version || 'Not verified'}
                    </p>
                    {check.state === 'catalog_verified' && check.catalog_tool_count !== null && (
                        <p>
                            {check.catalog_tool_count} catalog entries · {check.enabled_tool_count}{' '}
                            available read tools
                        </p>
                    )}
                    {check.groups.length > 0 ? (
                        <section aria-labelledby="frogman-groups-title" className="space-y-1">
                            <h3 id="frogman-groups-title" className="font-semibold">
                                Saved read groups
                            </h3>
                            <ul className="list-disc pl-5">
                                {check.groups.map(group => (
                                    <li key={group.id}>
                                        {groupLabels[group.id]} · {group.tool_count} tools ·{' '}
                                        {group.enabled ? 'Selected' : 'Off'} ·{' '}
                                        {group.requires_root === true
                                            ? 'Requires extra PBX administrator access'
                                            : group.requires_root === false
                                              ? 'Uses the token’s read access'
                                              : 'PBX access has not been checked'}
                                    </li>
                                ))}
                            </ul>
                            <p>
                                These are your saved choices. Each read still checks your account
                                permission and the PBX connection. Other tools are not made available.
                            </p>
                        </section>
                    ) : (
                        <p>
                            No read groups were returned by this check. AVA will not offer these tools.
                        </p>
                    )}
                    <p>
                        This checks the connection and supported information reads. It does not
                        place a phone call or change your group choices.
                    </p>
                </div>
            )}
            <Button
                variant="secondary"
                disabled={form.loading || form.saving || testing}
                onClick={() => void form.reload()}
            >
                Reload connection settings
            </Button>
            {groupPanel}
            <p className="text-sm">
                AVA saves the token and certificate privately. Protect the private settings volume and its backups.
                AVA never sends the token to the bot or returns the saved certificate here.
                Frogman is a separate project licensed under AGPL-3.0. AVA includes none of its code.
            </p>
        </section>
    );
}
