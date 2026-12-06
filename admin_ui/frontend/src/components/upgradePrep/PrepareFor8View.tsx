import HelpTooltip from '../ui/HelpTooltip';
import {Toggle} from '../ui/Toggle';
import {StorageCapacity} from './StorageCapacity';
import { ConfigCard } from '../ui/ConfigCard';
import {
    actionCopy,
    backupScope,
    backupWarning,
    callsScopeNote,
    checkedAge,
    hasKnownCodes,
    hostBackupPrerequisite,
    hostBackupPrerequisiteNext,
    hostBackupPrerequisiteCommand,
    observationCopy,
    ownBackupLabel,
    preparationGuide,
} from './presentation';
import type { PreparationItemId, PreparationReport } from './types';

interface Props {
    report?: PreparationReport;
    now?: number;
    status?: 'initial' | 'loading' | 'available' | 'stale' | 'error';
    onCheck?: () => void;
    onFinish?: () => void;
    ownBackup?: boolean;
    onOwnBackupChange?: (value: boolean) => void;
    saving?: boolean;
    message?: string | null;
}
const checks: { id: PreparationItemId; title: string; initial: string; next: string }[] = [
    {
        id: 'server',
        title: 'Server and storage',
        initial: 'The server and available storage have not been checked.',
        next: 'Make room for the upgrade and saved images before continuing.',
    },
    {
        id: 'ownership',
        title: 'Installation access',
        initial: 'Installation ownership and access have not been checked.',
        next: 'Access problems need review on the server. This page does not repair ownership.',
    },
    {
        id: 'accounts',
        title: 'People and sign-in',
        initial: 'Accounts and upgrade guidance have not been checked.',
        next: 'Review the selected release’s sign-in guidance.',
    },
    {
        id: 'config_agents',
        title: 'Agents and settings',
        initial: 'Agents, older context settings and credentials have not been checked.',
        next: 'These checks do not contact providers or change your settings.',
    },
    {
        id: 'active_calls',
        title: 'Active calls',
        initial: 'Current calls have not been checked.',
        next: 'Block new calls in your PBX, let current calls finish, then check again immediately before updating.',
    },
    {
        id: 'backup',
        title: 'Backup',
        initial: 'No backup has been verified.',
        next: 'A backup is recommended. Keep settings, private credentials and recovery copies private.',
    },
    {
        id: 'target',
        title: 'AVA 8.0 release',
        initial: 'AVA 8.0 is not available yet.',
        next: 'An available release and its prerequisites are needed before preparation can be saved.',
    },
];
const labels = {
    not_checked: 'Not checked',
    not_observed: 'Not observed',
    pass: 'Pass',
    attention: 'Attention',
    fail: 'Needs action',
};
const buttonClass =
    'rounded-md border border-border px-4 py-2 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50';
const hostTemplate = `TOOLS='/REPLACE_WITH_VERIFIED_EXTRACTED_TOOL_BUNDLE'
INSTALL='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
BACKUP='/REPLACE_WITH_NEW_PRIVATE_BACKUP_PATH_OUTSIDE_INSTALL'
case "$TOOLS:$INSTALL:$BACKUP" in *REPLACE_WITH*) echo 'Replace all placeholders after reviewing the guide.'; exit 1;; esac
bash "$TOOLS/scripts/ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --apply`;

export function PrepareFor8View({
    report,
    status = 'initial',
    now = Date.now(),
    onCheck,
    onFinish,
    ownBackup = false,
    onOwnBackupChange,
    saving = false,
    message,
}: Props) {
    const current = status === 'available';
    const verified = current && report?.backup?.state === 'verified';
    const checking = status === 'loading';
    const qualified =
        current &&
        report?.schema_version === 2 &&
        report.can_record &&
        report.items.every(hasKnownCodes);
    return (
        <section aria-label="Prepare for 8.0" className="w-full space-y-4">
            <header className="space-y-2">
                <h2 className="text-xl font-semibold">Prepare for 8.0</h2>
                <p>
                    Check this server and review the upgrade. Checking does not change settings,
                    stop AVA or start an update.
                </p>
                <a
                    href={preparationGuide}
                    target="_blank"
                    rel="noreferrer"
                    className="text-primary underline"
                >
                    Prepare for 8.0 guide
                </a>
            </header>
            {current && report?.resource_preflight && <StorageCapacity value={report.resource_preflight} label="Preparation storage capacity" />}
            <div
                aria-label="Preparation summary"
                aria-live="polite"
                aria-busy={checking}
                className="rounded-lg border border-border p-4 space-y-2"
            >
                <p>
                    {checking
                        ? 'Checking this server'
                        : current
                          ? 'Review the checks below'
                          : 'Check this server before continuing.'}
                </p>
                <p>
                    A backup is recommended. The preparation must be current when you start the 8.0
                    update.
                </p>
                {current && !verified && <p>{backupWarning}</p>}
                {message && (
                    <p role={status === 'error' || status === 'stale' ? 'alert' : 'status'}>
                        {message}
                    </p>
                )}
                <button
                    type="button"
                    className={buttonClass}
                    disabled={!onCheck || checking || saving}
                    onClick={onCheck}
                >
                    {status === 'initial' ? 'Check this server' : 'Check again'}
                </button>
            </div>
            {checks.map((check, index) => {
                const item = report?.items.find(entry => entry.id === check.id);
                return (
                    <ConfigCard key={check.id} title={`${index + 1}. ${check.title}`}>
                        <div className="space-y-3 break-words">
                            <p className="font-medium">
                                {current && item && hasKnownCodes(item)
                                    ? labels[item.state]
                                    : current
                                      ? 'Not observed'
                                      : 'Not checked'}
                            </p>
                            <p>{current && item ? observationCopy(item) : check.initial}</p>
                            {item?.checked_at && (
                                <p className="text-xs text-muted-foreground">
                                    {current ? 'Checked:' : 'Previous check:'}{' '}
                                    <time dateTime={item.checked_at}>
                                        {checkedAge(item.checked_at, now)} — {item.checked_at}
                                    </time>
                                </p>
                            )}
                            <p className="text-sm text-muted-foreground">{check.next}</p>
                            {check.id === 'active_calls' && (
                                <p className="text-sm text-muted-foreground">{callsScopeNote}</p>
                            )}
                            {current && item && item.actions.length > 0 && (
                                <ul className="list-disc pl-5">
                                    {Array.from(
                                        new Set(
                                            item.actions.map(
                                                action =>
                                                    actionCopy[action] ||
                                                    'Check again before continuing.'
                                            )
                                        )
                                    ).map(copy => (
                                        <li key={copy}>{copy}</li>
                                    ))}
                                </ul>
                            )}
                            {check.id === 'accounts' && (
                                <p>
                                    The command-line tool on the server is checked when you run{' '}
                                    <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-sm text-foreground border border-border">agent prepare-8</code>.
                                </p>
                            )}
                            {check.id === 'backup' && (
                                <>
                                    <p>{backupScope}</p>
                                    {verified && report?.backup && (
                                        <p>
                                            Backup verified on this server at{' '}
                                            {report.backup.completed_at} (
                                            {checkedAge(
                                                report.backup.completed_at || '',
                                                now
                                            ).toLowerCase()}
                                            ). Path: <code className="rounded bg-muted px-1 font-mono text-foreground">{report.backup.path}</code>.
                                        </p>
                                    )}
                                    {verified &&
                                        report?.backup?.provenance === 'operator_trusted' && (
                                            <p>
                                                This verification record is trusted from the server
                                                operator.
                                            </p>
                                        )}
                                    {current && !verified && (
                                        <p>
                                            {report?.backup?.reason === 'stale_or_changed'
                                                ? 'This backup is older than 24 hours or the installation changed since it was taken. Take a new backup or confirm you have your own.'
                                                : report?.backup?.reason === 'too_many_records'
                                                  ? 'Too many backup records were found. Move older records out of the backup-receipts folder in the AVA installation on the server, then check again.'
                                                  : report?.backup?.reason === 'not_found'
                                                    ? 'No completed backup has been found yet. Run the commands on this server, then check again.'
                                                    : 'AVA could not verify this backup. Review the recovery guide or choose your own backup.'}
                                        </p>
                                    )}
                                    {current && report?.backup?.reason === 'too_many_records' && <p>Backup receipt folder: <code className="rounded bg-muted px-1 font-mono text-foreground">data/upgrade-prep/backup-receipts</code>.</p>}
                                    <p>
                                        A verified backup counts for 24 hours. Making the backup
                                        stops AVA temporarily. Use your PBX’s maintenance
                                        destination, block new calls and wait for current calls to
                                        finish first.
                                    </p>
                                    {!verified && (
                                        <>
                                            <p>{hostBackupPrerequisite}</p>
                                            <p>{hostBackupPrerequisiteNext}</p>
                                            <pre className="overflow-auto whitespace-pre-wrap text-xs p-3">{hostBackupPrerequisiteCommand}</pre>
                                        </>
                                    )}
                                    <ol className="list-decimal pl-5 space-y-1">
                                        <li>
                                            Follow the guide to obtain and verify the complete
                                            published recovery-tool bundle. Do not use a single
                                            downloaded script.
                                        </li>
                                        <li>
                                            Connect to this AVA server in a persistent SSH session,
                                            using the account and Docker context that run AVA.
                                        </li>
                                        <li>
                                            Choose a new private backup folder outside the
                                            installation. Review the command template and answer the
                                            tool’s terminal confirmations.
                                        </li>
                                        <li>
                                            Keep the completed copy and return here to verify its
                                            completion record.
                                        </li>
                                    </ol>
                                    <details>
                                        <summary className="cursor-pointer">
                                            Host backup command template
                                        </summary>
                                        <pre className="overflow-auto whitespace-pre-wrap text-xs p-3">
                                            {hostTemplate}
                                        </pre>
                                    </details>
                                    <button
                                        type="button"
                                        disabled={!onCheck || checking || saving}
                                        onClick={onCheck}
                                        className={buttonClass}
                                    >
                                        Verify completed backup
                                    </button>
                                    <label className="flex items-start gap-2">
                                        <Toggle
                                            role="checkbox"
                                            checked={!verified && ownBackup}
                                            disabled={verified || !onOwnBackupChange || saving}
                                            onChange={event =>
                                                onOwnBackupChange?.(event.target.checked)
                                            }
                                        />
                                        {ownBackupLabel}
                                        <HelpTooltip content="An operator-managed backup is advisory and has not been verified by AVA. AVA cannot restore that backup for you." />
                                    </label>
                                    {!verified && ownBackup && (
                                        <p>
                                            Your own backup (not verified by AVA). Restore your own
                                            backup or snapshot if needed; AVA cannot restore it for
                                            you.
                                        </p>
                                    )}
                                </>
                            )}
                        </div>
                    </ConfigCard>
                );
            })}
            <div className="rounded-lg border border-border p-4 space-y-3">
                <p>
                    {current && report?.record?.state === 'valid'
                        ? `Preparation saved until ${report.record.expires_at}.`
                        : current && report?.record?.state === 'expired'
                          ? 'This check has expired. Check again.'
                          : 'No current preparation record has been saved.'}
                </p>
                {qualified && !verified && <p>{backupWarning}</p>}
                <button
                    type="button"
                    className={buttonClass}
                    onClick={onFinish}
                    disabled={!qualified || !onFinish || saving}
                >
                    {saving ? 'Saving preparation…' : 'Finish preparation'}
                </button>
                <p>
                    The 8.0 update saves a fresh preparation immediately before starting. Nothing
                    updates when you click Finish preparation.
                </p>
            </div>
        </section>
    );
}
