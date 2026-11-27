import { ConfigCard } from '../ui/ConfigCard';
import { actionCopy, checkedAge, hasKnownCodes, reasonCopy, unknownReason } from './presentation';
import { FormSwitch } from '../ui/FormComponents';
import type { PreparationItemId, PreparationReport } from './types';

interface Props {
    report?: PreparationReport;
    /** Clock for readable age only; never used to decide freshness or readiness. */
    now?: number;
    status?: 'initial' | 'loading' | 'available' | 'stale' | 'error';
    /** Internal T4 choice, not an operator preference or an implemented worker. */
    backupMethod?: 'undecided' | 'web' | 'host';
}
const checks: {
    id: Exclude<PreparationItemId, 'target'>;
    title: string;
    initial: string;
    next: string;
}[] = [
    {
        id: 'server',
        title: 'Server and storage',
        initial: 'Docker, available disk space, memory and swap have not been checked.',
        next: 'Make room for the upgrade and saved images. Allow about 1 minute for this check.',
    },
    {
        id: 'ownership',
        title: 'Installation access',
        initial: 'Installation ownership and access have not been checked.',
        next: 'Access problems need review on the server. This page does not repair ownership automatically.',
    },
    {
        id: 'accounts',
        title: 'People and sign-in',
        initial: 'Accounts and upgrade guidance have not been checked.',
        next: 'This check does not convert accounts. Review 8.0 account guidance before upgrading.',
    },
    {
        id: 'config_agents',
        title: 'Agents and settings',
        initial:
            'Agents, older context settings (replaced by Agents in 8.0) and credentials have not been checked.',
        next: 'These checks do not contact providers or change your settings.',
    },
    {
        id: 'active_calls',
        title: 'Calls and upgrade timing',
        initial: 'Current calls have not been checked.',
        next: 'Block new calls in your PBX, let current calls finish, then check again immediately before stopping AVA.',
    },
    {
        id: 'backup',
        title: 'Save a verified recovery backup',
        initial: 'No verified backup is available yet.',
        next: 'The backup saves settings, private credentials, databases, local code and the exact running software. Keep it private.',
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
    'rounded-md border border-border px-4 py-2 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary';

/** Presentation only: the server owns all facts and readiness decisions. No I/O. */
export function PrepareFor8View({
    report,
    status = 'initial',
    backupMethod = 'undecided',
    now = Date.now(),
}: Props) {
    const current = status === 'available';
    const target = report?.items.find(item => item.id === 'target');
    return (
        <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-6 text-foreground">
            <header className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-3">
                    <h1 className="text-2xl font-semibold">Prepare for 8.0</h1>
                    <button disabled className={buttonClass}>
                        Upgrade guide (not available yet)
                    </button>
                </div>
                <p>
                    Check this server, save a verified backup, then review the upgrade. Your
                    settings and calls stay in place until you choose to make the backup.
                </p>
                <p className="text-sm text-muted-foreground">
                    Allow about 10–30 minutes for a small backup, plus the checks. The update itself
                    can take 20–60 minutes or longer.
                </p>
                <p>
                    8.0 release:{' '}
                    {current && target
                        ? hasKnownCodes(target)
                            ? labels[target.state]
                            : 'Not observed'
                        : 'not checked yet'}
                    . A release must be available before preparation can be completed.
                </p>
                {current && target && (
                    <p className="text-sm text-muted-foreground">
                        {hasKnownCodes(target) ? reasonCopy[target.reason] : unknownReason}
                    </p>
                )}
            </header>
            <section
                aria-label="Preparation summary"
                className="rounded-lg border border-border bg-muted/30 p-4 space-y-2"
                aria-live="polite"
                aria-busy={status === 'loading'}
            >
                <p className="font-semibold">
                    {status === 'loading'
                        ? 'Checking this server'
                        : status === 'stale'
                          ? 'Check again before continuing'
                          : status === 'error'
                            ? 'Checks could not be loaded'
                            : current
                              ? 'Review the checks below'
                              : 'Start by checking this server'}
                </p>
                <p>
                    {status === 'initial'
                        ? 'Nothing has been checked yet. No backup has been verified.'
                        : 'A current, verified backup and preparation record are required before upgrading.'}
                </p>
                {status === 'error' && (
                    <p role="alert">
                        The current result is unknown. Check again; do not assume earlier results
                        still apply.
                    </p>
                )}
                <button disabled className={buttonClass}>
                    {status === 'initial' ? 'Check this server' : 'Check again'}
                </button>
                <p className="text-sm text-muted-foreground">Checks are not available yet.</p>
            </section>
            <div className="space-y-4">
                {checks.map((check, index) => {
                    const item = report?.items.find(entry => entry.id === check.id);
                    return (
                        <ConfigCard key={check.id} title={`${index + 1}. ${check.title}`}>
                            <div className="min-w-0 space-y-3 break-words">
                                <p className="text-sm font-medium">
                                    {current && item
                                        ? hasKnownCodes(item)
                                            ? labels[item.state]
                                            : 'Not observed'
                                        : status === 'initial'
                                          ? 'Not checked'
                                          : 'Not current'}
                                </p>
                                <p>
                                    {!current || !item || item.state === 'not_checked'
                                        ? check.initial
                                        : hasKnownCodes(item)
                                          ? reasonCopy[item.reason]
                                          : unknownReason}
                                </p>
                                {item?.checked_at && (
                                    <p className="text-xs text-muted-foreground">
                                        {current ? 'Checked:' : 'Previous check:'}{' '}
                                        <time dateTime={item.checked_at}>
                                            {checkedAge(item.checked_at, now)} — {item.checked_at}
                                        </time>
                                    </p>
                                )}
                                <p className="text-sm text-muted-foreground">{check.next}</p>
                                {current && item && item.actions.length > 0 && (
                                    <ul className="list-disc space-y-1 pl-5 text-sm">
                                        {Array.from(
                                            new Set(
                                                item.actions.map(action =>
                                                    Object.prototype.hasOwnProperty.call(
                                                        actionCopy,
                                                        action
                                                    )
                                                        ? actionCopy[action]
                                                        : 'Check again before continuing.'
                                                )
                                            )
                                        ).map(copy => (
                                            <li key={copy}>{copy}</li>
                                        ))}
                                    </ul>
                                )}
                                {check.id === 'accounts' && (
                                    <>
                                        <p>
                                            8.0 copies each existing login to a named administrator
                                            with the same password. A login still using the default
                                            password will need a one-time reset on the server. API
                                            keys created by the shared admin login stop working
                                            after 8.0 and must be created again from a named
                                            account.
                                        </p>
                                        <p>
                                            Before upgrading to 8.0, install the <code>agent</code>{' '}
                                            CLI version specified in that release’s trusted upgrade
                                            instructions. Check{' '}
                                            <code>agent users first-password --help</code> on the
                                            server before upgrading. Updating the Web UI alone does
                                            not update the server’s CLI.
                                        </p>
                                    </>
                                )}
                                {check.id === 'active_calls' && (
                                    <p>
                                        {current &&
                                        item &&
                                        hasKnownCodes(item) &&
                                        (item.state === 'pass' || item.state === 'attention') &&
                                        item.counts?.active_calls !== undefined
                                            ? `${item.counts.active_calls} active calls reported.`
                                            : 'If AVA cannot see the engine, it cannot confirm that calls have finished.'}
                                    </p>
                                )}
                                {check.id === 'backup' && (
                                    <>
                                        <p>
                                            AVA cannot answer calls while it is stopped. Use your
                                            PBX’s maintenance destination during this time.
                                        </p>
                                        <p className="text-sm text-muted-foreground">
                                            Allow about 10–30 minutes for a small backup; larger
                                            backups take longer. The destination and verification
                                            result are not available yet.
                                        </p>
                                        {backupMethod === 'web' ? (
                                            <>
                                                <FormSwitch
                                                    disabled
                                                    label="I have blocked new calls and current calls have finished"
                                                />
                                                <button disabled className={buttonClass}>
                                                    Stop AVA and make the backup now
                                                </button>
                                            </>
                                        ) : backupMethod === 'host' ? (
                                            <>
                                                <p>
                                                    Use the reviewed interactive host backup
                                                    procedure on the server. A supported command and
                                                    completed backup receipt are required before
                                                    verification.
                                                </p>
                                                <button disabled className={buttonClass}>
                                                    Verify completed backup
                                                </button>
                                            </>
                                        ) : (
                                            <p>The backup method is not available yet.</p>
                                        )}
                                    </>
                                )}
                            </div>
                        </ConfigCard>
                    );
                })}
                <ConfigCard title="7. Finish preparation and review the update">
                    <div className="space-y-3">
                        <p>No preparation record has been created.</p>
                        <p>
                            Finish preparation only after the server has verified the backup and all
                            current checks. A release observation alone does not make this
                            installation ready.
                        </p>
                        <button disabled className={buttonClass}>
                            Finish preparation
                        </button>
                        <p className="text-sm text-muted-foreground">
                            If a backup fails or its status is unknown, keep the same job evidence
                            and review it before continuing. Do not automatically retry or restore.
                        </p>
                    </div>
                </ConfigCard>
            </div>
        </main>
    );
}
