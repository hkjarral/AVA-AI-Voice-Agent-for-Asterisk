import type { PreparationItem } from './types';
/** Fixed operator copy only; state and readiness always come from the server. */
export const reasonCopy: Record<string, string> = {
    not_checked: 'This check has not run yet.',
    invalid_observation:
        'This result could not be observed reliably. Check again before continuing.',
    input_changed: 'The inputs changed while checking. Check again.',
    input_too_large:
        'The inputs exceed the supported check limits. Review them before checking again.',
    server_available: 'The server and storage checks are available.',
    server_unavailable: 'The server could not be checked.',
    disk_low: 'Available storage needs attention before the upgrade and backup.',
    ownership_matches: 'Installation ownership matches the checked installation.',
    ownership_mismatch: 'Installation ownership needs review on the server.',
    ownership_unavailable: 'Installation ownership could not be observed.',
    accounts_readable: 'The existing account data could be read. This does not convert accounts.',
    accounts_unavailable: 'The existing account data could not be checked.',
    agents_readable:
        'Agent metadata could be read. This alone does not validate all settings or test migration.',
    agents_missing: 'Agent metadata is missing. Review Agents before continuing.',
    agents_older_schema: 'Agent metadata uses an older schema and needs review.',
    legacy_import_pending: 'Older context settings still need review for import into Agents.',
    agent_slug_collisions: 'Agent identifiers conflict and need review.',
    config_unavailable: 'Settings could not be checked.',
    config_invalid: 'Settings are invalid and need correction before continuing.',
    calls_idle: 'The engine reported no active calls at the checked time.',
    calls_active: 'The engine reported active calls. Let them finish before stopping AVA.',
    calls_unavailable:
        "AVA could not read the engine's call count. Check on the phone system that no calls are active before you start.",
    backup_verified:
        'The server reported a verified backup observation. A current bound preparation record is still required.',
    backup_unavailable: 'No verified backup observation is available.',
    target_resolved: 'The upgrade release was resolved at the checked time.',
    target_unavailable: 'The upgrade release could not be resolved. It may not be available yet.',
};
export const actionCopy: Record<string, string> = {
    run_checks: 'Check this server before continuing.',
    check_again: 'Check again before continuing.',
    check_server: 'Review server access, then check again.',
    review_storage: 'Review available disk space and the space needed for saved images and backup.',
    review_ownership:
        'Review installation ownership on the server; do not change it automatically.',
    review_accounts: 'Review account access and the 8.0 sign-in guidance.',
    review_agents: 'Review Agents and older context settings before continuing.',
    review_settings: 'Review and correct settings, then check again.',
    wait_for_calls: 'Block new calls in the PBX and wait for current calls to finish.',
    check_calls: 'Check engine connectivity, then check calls again.',
    review_backup: 'Review the supported backup procedure and its verification result.',
    check_release: 'Check release availability again before finishing preparation.',
};
export const unknownReason = 'This result is not understood. Check again before continuing.';
export function checkedAge(stamp: string, now: number): string {
    const elapsed = now - Date.parse(stamp);
    if (!Number.isFinite(elapsed)) return 'Age unavailable';
    if (elapsed < 0) return 'Check time is ahead of this browser';
    const minutes = Math.floor(elapsed / 60000);
    if (minutes === 0) return 'Less than a minute ago';
    if (minutes < 60) return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'} ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} ${hours === 1 ? 'hour' : 'hours'} ago`;
    const days = Math.floor(hours / 24);
    return `${days} ${days === 1 ? 'day' : 'days'} ago`;
}

/** Unknown vocabulary is not a displayable current observation, even with a pass state. */
export function hasKnownCodes(item: PreparationItem): boolean {
    if (item.id === 'active_calls' && ['calls_idle', 'calls_active'].includes(item.reason)) {
        const count = item.counts?.active_calls;
        if (
            !item.checked_at ||
            !Number.isFinite(Date.parse(item.checked_at)) ||
            typeof count !== 'number' ||
            !Number.isInteger(count) ||
            count < 0 ||
            count > 10000
        )
            return false;
        if (
            item.reason === 'calls_idle'
                ? item.state !== 'pass' || count !== 0
                : item.state !== 'attention' || count <= 0
        )
            return false;
    }
    if (
        item.id === 'active_calls' &&
        item.reason === 'calls_unavailable' &&
        item.state !== 'not_observed'
    )
        return false;
    return (
        Object.prototype.hasOwnProperty.call(reasonCopy, item.reason) &&
        item.actions.every(action => Object.prototype.hasOwnProperty.call(actionCopy, action))
    );
}

export const callsScopeNote =
    "This reads the count from the engine's own status endpoint. Before upgrading, confirm on the phone system that no calls are active; the upgrade asks you to confirm this again.";
export function observationCopy(item: PreparationItem): string {
    if (item.id !== 'active_calls')
        return hasKnownCodes(item) ? reasonCopy[item.reason] : unknownReason;
    const count = item.counts?.active_calls;
    if (hasKnownCodes(item) && item.checked_at && Number.isFinite(Date.parse(item.checked_at))) {
        const localTime = new Date(item.checked_at).toLocaleString(undefined, {
            timeZoneName: 'short',
        });
        if (item.reason === 'calls_idle' && item.state === 'pass' && count === 0)
            return `No active calls were reported by the engine at ${localTime}.`;
        if (
            item.reason === 'calls_active' &&
            item.state === 'attention' &&
            typeof count === 'number' &&
            Number.isInteger(count) &&
            count > 0 &&
            count <= 10000
        )
            return `${count} active calls were reported by the engine at ${localTime}. Wait until they finish.`;
    }
    return reasonCopy.calls_unavailable;
}
