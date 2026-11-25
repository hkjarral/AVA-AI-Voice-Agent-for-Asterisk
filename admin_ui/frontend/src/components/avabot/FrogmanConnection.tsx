import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { useSettingsForm } from '../../hooks/useSettingsForm';
import { Button, TextInput, Toggle } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { SecretInput } from '../ui/SecretInput';
import { SaveBar } from '../ui/SaveBar';

const api = '/api/frogman';
type Settings = { version: number; enabled: boolean; origin: string; token_set: boolean };
const groupLabels = {
    inventory_counts: 'Configuration counts',
    extension_directory: 'Extension directory',
    trunk_directory: 'Phone-line directory',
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
        row.groups.reduce((sum, group) => sum + group.tool_count, 0) >
            (row.catalog_tool_count ?? 500) ||
        row.groups.reduce((sum, group) => sum + (group.enabled ? group.tool_count : 0), 0) !==
            row.enabled_tool_count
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
function guidance(state: string) {
    switch (state) {
        case 'catalog_verified':
            return 'Catalog checked. This proves the reported version and catalog shape only, not phone service or tool permission.';
        case 'authentication_failed':
            return 'Frogman refused the token. Ask the PBX administrator for an active dedicated read-level token, replace it here, save and test again. Never paste it into chat.';
        case 'untested_version':
            return 'This version has not been tested. Use the tested version shown below or wait for a reviewed connector update; tools remain unavailable.';
        case 'private_storage_required':
            return 'Core’s private Admin storage is unavailable. Ask the installation operator to check it before saving a token. Shared Environment settings are not supported.';
        case 'configuration_changed':
            return 'Connection settings changed during the check. Reload connection settings and test again.';
        case 'disabled':
            return 'Connection checks are off. Save an origin and token, then explicitly enable the connection when you want to test it.';
        case 'not_configured':
            return 'Save the PBX HTTPS origin and a dedicated read-level token before testing.';
        case 'busy':
            return 'Another connection check is running. Wait a moment and test again.';
        case 'redirect_refused':
            return 'The address redirected. Ask the PBX administrator for its direct HTTPS origin and a trusted certificate; redirects are not followed.';
        default:
            return 'AVA could not verify the connection. Check the PBX address, trusted certificate and dedicated token with the PBX administrator, then test again.';
    }
}

export default function FrogmanConnection({ canManage }: { canManage: boolean }) {
    const [token, setToken] = useState('');
    const [remove, setRemove] = useState(false);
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
        uncommitted: !!token || remove,
        preparing: testing,
        canSave: value =>
            canManage &&
            !needsReload &&
            !testing &&
            (!value.origin || !!origin(value.origin)) &&
            (!value.enabled ||
                (!!origin(value.origin) && (!!token || (value.token_set && !remove)))) &&
            (!value.token_set ||
                origin(value.origin) === origin(accepted.current?.origin || '') ||
                !!token ||
                (remove && !value.enabled)),
        save: async value => {
            const replacement = token;
            setToken('');
            setCheck(null);
            setTestError('');
            try {
                const body = {
                    expected: value.version,
                    enabled: value.enabled,
                    origin: value.origin.trim(),
                    ...(replacement ? { token: replacement } : remove ? { token: null } : {}),
                };
                accepted.current = settings((await axios.put(api + '/settings', body)).data);
                setRemove(false);
            } catch {
                setNeedsReload(true);
                throw new Error(
                    'AVA could not confirm the saved connection. Reload connection settings and check the saved state before trying again. A replacement token must be entered again if needed.'
                );
            }
        },
        acceptedValue: value => accepted.current ?? value,
    });
    const value = form.value;
    const dirty = form.dirty || !!token || remove;
    const changedOrigin =
        !!value?.token_set && origin(value.origin) !== origin(form.savedValue?.origin || '');
    const disabled = form.loading || form.saving || testing || needsReload;
    const canSave =
        canManage &&
        !disabled &&
        !!value &&
        (!value.origin || !!origin(value.origin)) &&
        (!value.enabled || (!!origin(value.origin) && (!!token || (value.token_set && !remove)))) &&
        (!changedOrigin || !!token || (remove && !value.enabled));
    function change(next: Partial<Settings>) {
        setCheck(null);
        setTestError('');
        form.setValue(old => ({ ...old, ...next }));
    }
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
                    'AVA could not verify the connection result. Reload connection settings, check the certificate and token, then test again.'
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
                    Optional FreePBX connector · Frogman
                </h2>
                <HelpTooltip
                    ariaLabel="About the optional Frogman connector"
                    content="Core checks the remote HTTPS catalog. This does not enable tools, change PBX configuration or give the bot a credential. AVA works without this add-on."
                />
            </div>
            <p>
                AVA never installs Frogman. Your PBX administrator installs it separately on FreePBX
                17. This optional connection starts off; existing Asterisk checks and chat features
                work without it.
            </p>
            <p>
                Only tools in a reviewed tool manifest may be offered. Saving or testing this
                connection does not enable tools. Group availability comes from the checked backend;
                this screen has no group switches.
            </p>
            <ol className="list-decimal space-y-1 pl-5 text-sm">
                <li>
                    Ask your PBX administrator to install the tested Frogman release, 2.9.2. Native
                    FreePBX verification is still pending.
                </li>
                <li>
                    Obtain the direct PBX HTTPS origin and a dedicated read-level token. Core must
                    trust its certificate. Do not put the token in shared Environment settings or
                    chat.
                </li>
                <li>
                    Save the address and token below, enable connection checks, save, then select
                    Test connection. No check runs automatically.
                </li>
            </ol>
            {form.loading && <p role="status">Loading private connection settings…</p>}
            {!!form.error && !value && (
                <p role="alert">
                    Could not read the connection settings. Check your configuration-read access and
                    Core’s private Admin storage, then reload.
                </p>
            )}
            {value && (
                <>
                    {canManage ? (
                        <fieldset disabled={disabled} className="min-w-0 space-y-3">
                            <label className="flex items-center gap-2">
                                <Toggle
                                    checked={value.enabled}
                                    onChange={event => change({ enabled: event.target.checked })}
                                />{' '}
                                Enable Frogman connection checks
                            </label>
                            <label className="block text-sm">
                                PBX HTTPS origin
                                <TextInput
                                    value={value.origin}
                                    maxLength={512}
                                    placeholder="https://pbx.example.invalid"
                                    autoComplete="off"
                                    onChange={event => change({ origin: event.target.value })}
                                />
                            </label>
                            <p className="text-sm">
                                Use only the HTTPS origin: no API path, login, query or fragment.
                                HTTP, redirects and untrusted certificates are refused.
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
                                tooltip="Write-only in Core’s private Admin storage. Leave the saved token unchanged at the same origin, or choose Replace. A changed origin requires a fresh, different token."
                            />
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
                                    A changed origin requires a fresh, different token, or remove
                                    the saved token while checks are off.
                                </p>
                            )}
                        </fieldset>
                    ) : (
                        <div className="space-y-1">
                            <p>Connection checks: {value.enabled ? 'On' : 'Off'}</p>
                            <p>PBX HTTPS origin: {value.origin || 'Not configured'}</p>
                            <p>{value.token_set ? 'Token saved in Core' : 'No token saved'}</p>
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
                                ? 'No current catalog check. Saved settings do not prove a connection.'
                                : 'Connection checks are off.'}
                        </p>
                    )}
                </>
            )}
            {testError && <p role="alert">{testError}</p>}
            {check && (
                <div data-testid="frogman-check-result" className="space-y-1" role="status">
                    <p>{guidance(check.state)}</p>
                    <p>
                        Tested upstream version: {check.tested_version} · Reported version:{' '}
                        {check.version || 'Not verified'}
                    </p>
                    {check.state === 'catalog_verified' && check.catalog_tool_count !== null && (
                        <p>
                            {check.catalog_tool_count} catalog entries · {check.enabled_tool_count}{' '}
                            enabled tools reported by Core
                        </p>
                    )}
                    {check.groups.length > 0 ? (
                        <section aria-labelledby="frogman-groups-title" className="space-y-1">
                            <h3 id="frogman-groups-title" className="font-semibold">
                                Advertised tool groups
                            </h3>
                            <ul className="list-disc pl-5">
                                {check.groups.map(group => (
                                    <li key={group.id}>
                                        {groupLabels[group.id]} · {group.tool_count} tools ·{' '}
                                        {group.enabled ? 'Enabled' : 'Off'} ·{' '}
                                        {group.requires_root === true
                                            ? 'Requires root-level PBX permission'
                                            : group.requires_root === false
                                              ? 'No direct root escalation declared'
                                              : 'PBX privilege requirements not verified'}
                                    </li>
                                ))}
                            </ul>
                            <p>
                                These are Core’s advertised settings, not a grant to use a tool.
                                Each request still needs its own authorization. Other catalog
                                entries are not made available by this list.
                            </p>
                        </section>
                    ) : (
                        <p>
                            0 enabled tools. No reviewed groups were advertised by this check; tool
                            offering remains held.
                        </p>
                    )}
                    <p>
                        This is not a test of call service, an upstream source-hash verification or
                        permission to run tools. No group editing controls are available here.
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
            <section aria-labelledby="frogman-manual-title" className="space-y-2 border-t pt-3">
                <h3 id="frogman-manual-title" className="font-semibold">
                    Change ring group members in FreePBX
                </h3>
                <p>
                    AVA will not commit this change remotely: Frogman cannot reliably detect a
                    competing edit or a duplicate execution after a lost receipt. Make the change in
                    FreePBX so you can review the current member list.
                </p>
                <ol className="list-decimal space-y-1 pl-5 text-sm">
                    <li>Open Applications.</li>
                    <li>Open Ring Groups.</li>
                    <li>Choose the group.</li>
                    <li>Edit the member list.</li>
                    <li>Select Submit.</li>
                    <li>Select Apply Config.</li>
                </ol>
                <p>
                    A bounded preview and reviewed read tools are separate from committing a change.
                    Extension diagnosis that qualifies a device sends a test request to the phone
                    and must use approval actions; it is never an ordinary read.
                </p>
            </section>
            <p className="text-sm">
                Setup guidance recorded 25 November 2026. The token stays in Admin-private storage;
                protect its backups as credentials. It is never returned by these settings or sent
                to the bot.
            </p>
        </section>
    );
}
