import ReactMarkdown from 'react-markdown';
import guidedSetup from '../../content/pbx-guided-setup.md?raw';
import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import HelpTooltip from '../ui/HelpTooltip';
import { Button, Field, Select, TextInput, Toggle } from '../ui';
import { AgentRouteTest } from './AgentRouteTest';
import { ConnectionCheckList, type Report } from './ConnectionCheckList';
import type { SocketDetection } from './ControlSocketAccess';

type Step = { name: string; outcome: string; detail: string };
type FileTarget = { target: string; path: string };
type Detection = SocketDetection & { flavour?: string; config_dir?: string | null; mode: string; already_connected: boolean; guidance: string; missing: string[] };
type Setup = {
    journal_damaged?: boolean;
    manual_recovery?: Recovery;
    detection?: Detection;
    open_run?: {
        run_id: string;
        state: string;
        step: string;
        steps: Step[];
        recovery?: Recovery;
        operation_active?: boolean | null;
    };
    guided_files?: { path: string; text: string; instruction: string }[];
    guided_credentials?: string;
    guided_phone_context?: string;
    test_extensions?: { number: string; agent: string }[] | null;
    undo_targets?: FileTarget[];
    undo_proof?: string;
};
type Target = FileTarget & {
    changed: boolean;
    needs_decision: boolean;
    masked_preview: string;
    masked_diff: string;
    warnings: string[];
};
type Preview = { plan_id: string; plan: { status: string; targets: Target[] } };
type Recovery = {
    commands?: string[];
    instructions: string;
    preimage_directory?: string;
    files: (FileTarget & {
        state: string;
        preimage: string;
        preimage_sha256: string;
        commands: string[];
    })[];
};
type Run = { outcome: string; steps: Step[]; message: string; recovery?: Recovery };
type Action = 'plan' | 'apply' | 'undo' | 'resolve';
const headings: Record<string, string> = {
    applied: 'Setup applied',
    already_up_to_date: 'Already up to date',
    rolled_back: 'Changes rolled back',
    rollback_failed: 'Rollback failed',
    refused: 'Setup refused',
};
const codeStyle =
    'max-w-full overflow-x-auto whitespace-pre-wrap break-all rounded bg-muted p-2 text-xs';
function Steps({ steps }: { steps?: Step[] }) {
    if (!steps?.length) return null;
    return (
        <ol aria-label="Recorded steps" className="space-y-1 text-sm">
            {steps.map((s, i) => (
                <li key={i}>
                    <span className="font-medium">
                        {s.name.replace(/_/g, ' ')} · {s.outcome}
                    </span>
                    <p>{s.detail}</p>
                </li>
            ))}
        </ol>
    );
}
function RecoveryInstructions({ recovery }: { recovery: Recovery }) {
    return (
        <div className="space-y-2">
            <p>{recovery.instructions}</p>
            {recovery.preimage_directory && (
                <p className="break-all">Recovery directory: {recovery.preimage_directory}</p>
            )}
            {Boolean(recovery.commands?.length) && (
                <pre className={codeStyle}>{recovery.commands?.join('\n')}</pre>
            )}
            {recovery.files?.map(file => (
                <div key={file.target} className="space-y-1">
                    <h4 className="break-all font-medium">
                        {file.path} · {file.state}
                    </h4>
                    <p className="break-all">Recorded copy: {file.preimage}</p>
                    <p className="break-all">Recorded SHA-256: {file.preimage_sha256}</p>
                    <pre className={codeStyle}>{file.commands.join('\n')}</pre>
                </div>
            ))}
        </div>
    );
}
function Result({ run, undo }: { run: Run; undo: boolean }) {
    const failed = ['rollback_failed', 'refused'].includes(run.outcome);
    return (
        <section
            role={failed ? 'alert' : 'status'}
            className={'min-w-0 rounded border p-3 ' + (failed ? 'border-danger' : 'border-border')}
        >
            <h3 className="font-semibold">
                {undo && run.outcome === 'applied'
                    ? 'Undo completed'
                    : (headings[run.outcome] ?? 'Setup outcome unavailable')}
            </h3>
            <p>{run.message}</p>
            <Steps steps={run.steps} />
            {run.recovery && <RecoveryInstructions recovery={run.recovery} />}
        </section>
    );
}
function Consent({
    label,
    help,
    checked,
    onChange,
}: {
    label: string;
    help: string;
    checked: boolean;
    onChange: (v: boolean) => void;
}) {
    return (
        <Field label={label} help={help}>
            <Toggle role="checkbox" checked={checked} onChange={e => onChange(e.target.checked)} />
        </Field>
    );
}

type WizardCallbacks = {
    onBusyChange?: (busy: boolean) => void;
    onOperation?: () => Promise<void>;
};
function SetupTransaction({
    location,
    onRefresh,
    onSocketCheck,
    onBusyChange,
    onOperation,
    targetAgent,
    externalControls,
    onRegisterDetection,
    systemPhone = false,
    onExtensionObserved,
}: {
    externalControls?: boolean;
    onRegisterDetection?: (run: () => Promise<void>) => void;
    targetAgent?: string;
    systemPhone?: boolean;
    onExtensionObserved?: (number: string | null) => void;
    location: 'wizard' | 'asterisk';
    onRefresh: () => void;
    onSocketCheck?: (result?: SocketDetection) => void;
} & WizardCallbacks) {
    const [extensionAction, setExtensionAction] = useState('keep');
    const [number, setNumber] = useState('');
    const [copyNotice, setCopyNotice] = useState('');
    const [agent, setAgent] = useState('');
    const [agents, setAgents] = useState<{ slug: string; display_name: string }[]>([]);
    useEffect(() => {
        if (extensionAction !== 'set' || targetAgent) return;
        let cancelled = false;
        axios
            .get('/api/agents')
            .then(({ data }) => {
                if (!cancelled && Array.isArray(data))
                    setAgents(data.filter(row => row.is_active && row.slug !== 'ava-system-phone'));
            })
            .catch(() => {
                if (!cancelled) setAgents([]);
            });
        return () => {
            cancelled = true;
        };
    }, [extensionAction, targetAgent]);
    const validExtension =
        extensionAction !== 'set' ||
        (/^[0-9]{1,16}$/.test(number) && Boolean(targetAgent || agent));
    const [setup, setSetup] = useState<Setup | null>(null);
    const [error, setError] = useState('');
    const [detecting, setDetecting] = useState(true);
    useEffect(() => {
        onSocketCheck?.(detecting ? undefined : setup?.detection);
    }, [detecting, setup, onSocketCheck]);
    const [preview, setPreview] = useState<Preview | null>(null);
    const [consent, setConsent] = useState(false),
        [replace, setReplace] = useState(false);
    const [reviewUndo, setReviewUndo] = useState(false),
        [undoConsent, setUndoConsent] = useState(false);
    const [busy, setBusy] = useState<Action | null>(null);
    const [result, setResult] = useState<{ run: Run; undo: boolean } | null>(null);
    const active = useRef(false),
        request = useRef(0),
        lock = useRef(false);
    const read = useCallback(async () => {
        const ticket = ++request.current;
        try {
            const { data } = await axios.get<Setup>('/api/pbx/detect');
            if (!data?.detection && !data?.open_run && !data?.journal_damaged) throw Error();
            if (active.current && ticket === request.current) {
                setSetup(data);
                if (systemPhone) onExtensionObserved?.(
                    data.test_extensions?.find(route => route.agent === 'ava-system-phone')?.number ?? null
                );
            }
        } catch {
            if (active.current && ticket === request.current) {
                setSetup(null);
                if (systemPhone) onExtensionObserved?.(null);
                setPreview(null);
                setReviewUndo(false);
                setError(
                    'Setup detection is unavailable. Run detection again to review the current state.'
                );
            }
        } finally {
            if (active.current && ticket === request.current) setDetecting(false);
        }
    }, [systemPhone, onExtensionObserved]);
    const resetApproval = () => {
        setPreview(null);
        setConsent(false);
        setReplace(false);
        setReviewUndo(false);
        setUndoConsent(false);
    };
    useEffect(() => {
        active.current = true;
        void read();
        return () => {
            active.current = false;
        };
    }, [read]);
    const open = setup?.open_run;
    const unfinished = open?.state === 'running' || open?.state === 'rolling_back';
    const live = unfinished && open?.operation_active !== false;
    useEffect(() => {
        if (!live && busy !== 'apply' && busy !== 'resolve' && busy !== 'undo') return;
        let cancelled = false,
            timer: ReturnType<typeof setTimeout>;
        async function poll() {
            await read();
            if (!cancelled) timer = setTimeout(poll, 1500);
        }
        timer = setTimeout(poll, 1000);
        return () => {
            cancelled = true;
            clearTimeout(timer);
        };
    }, [busy, live, read]);
    function refresh() {
        resetApproval();
        setResult(null);
        setError('');
        setDetecting(true);
        void read();
        onRefresh();
    }
    useEffect(() => {
        onRegisterDetection?.(async () => {
            resetApproval(); setResult(null); setError(''); setDetecting(true);
            await read();
        });
    }, [onRegisterDetection, read]);
    async function act(action: Action) {
        if (lock.current || (action === 'plan' && !validExtension)) return;
        const needsReplacement = preview?.plan.targets.some(target => target.needs_decision);
        if (action === 'apply' && (!preview || !consent || (needsReplacement && !replace))) return;
        if (
            action === 'undo' &&
            (!undoConsent || !reviewUndo || !setup?.undo_proof || !setup.undo_targets?.length)
        )
            return;
        if (action === 'resolve' && !open) return;
        lock.current = true;
        onBusyChange?.(true);
        setBusy(action);
        setError('');
        setResult(null);
        const body =
            action === 'apply'
                ? {
                      plan_id: preview!.plan_id,
                      consent: true,
                      replace_edit: Boolean(needsReplacement && replace),
                  }
                : action === 'undo'
                  ? { consent: true, expected_ownership: setup!.undo_proof }
                  : action === 'resolve'
                    ? { run_id: open!.run_id }
                    : extensionAction === 'keep'
                      ? {}
                      : {
                            test_extension:
                                extensionAction === 'remove'
                                    ? null
                                    : { number, agent: targetAgent || agent },
                            ...(targetAgent ? { extension_target: systemPhone ? 'system:call_ava' : targetAgent } : {}),
                        };
        try {
            const { data } = await axios.post('/api/pbx/' + action, body);
            if (!active.current) return;
            if (action === 'plan') {
                if (!data?.plan_id || !Array.isArray(data.plan?.targets)) throw Error();
                setPreview(data);
                setConsent(false);
                setReplace(false);
            } else {
                if (!headings[data?.outcome]) throw Error();
                setResult({ run: data, undo: action === 'undo' });
                resetApproval();
                await read();
                onRefresh();
            }
        } catch (failure) {
            if (active.current) {
                resetApproval();
                setError(
                    action === 'plan'
                        ? extensionAction === 'set' &&
                          (failure as { response?: { status?: number } })?.response?.status === 409
                            ? 'The number may already be in use, or its route could not be verified. Check the loaded dialplan before retrying.'
                            : 'The preview could not be verified. Run detection again before retrying.'
                        : 'The operation result could not be verified. Check the setup journal before taking another action.'
                );
                await read();
            }
        } finally {
            if (active.current && action !== 'plan') await onOperation?.();
            lock.current = false;
            if (active.current) {
                setBusy(null);
                onBusyChange?.(false);
            }
        }
    }
    const phoneDialplan = setup?.guided_phone_context &&
        setup.guided_phone_context + '\n[from-internal-custom]\nexten => ' +
        (/^[0-9]{1,16}$/.test(number) ? number : '<unused-internal-number>') + ',1,Goto(ava-system-phone,s,1)\n';
    async function copyPhoneDialplan() {
        if (!phoneDialplan) return;
        try {
            await navigator.clipboard.writeText(phoneDialplan);
            setCopyNotice('Dialplan copied.');
        } catch {
            setCopyNotice('Select the dialplan above and copy it manually.');
        }
    }
    const mode = setup?.detection?.mode;
    const automatic = mode === 'automatic',
        guided = mode === 'guided_same_host' || mode === 'guided_remote';
    return (
        <>
            <section
                id={systemPhone ? 'call-ava-extension-setup' : 'pbx-setup'}
                aria-label="Asterisk setup"
                className="min-w-0 space-y-3 rounded-lg border bg-card p-4"
            >
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <h2 className="text-lg font-semibold">
                        {targetAgent ? 'Internal extension setup' : 'Asterisk setup'}
                    </h2>
                    {!externalControls && <Button
                        variant="secondary"
                        disabled={detecting || Boolean(busy)}
                        onClick={refresh}
                    >
                        Run detection again
                    </Button>}
                </div>
                {error && <p role="alert">{error}</p>}
                {detecting && <p role="status">Detecting Asterisk…</p>}
                {externalControls && !detecting && setup?.detection && <dl aria-label="Asterisk detection" className="grid gap-3 text-sm sm:grid-cols-2">
                    {[
                        ['Asterisk flavour', setup.detection.flavour || 'Not detected', 'Asterisk flavour reported by the existing PBX detection.'],
                        ['Asterisk version', setup.detection.version || 'Not detected', 'Version observed by the existing PBX detection.'],
                        ['Configuration path', setup.detection.config_dir || 'Not checked from here', 'Configuration directory observed on the Asterisk host.'],
                        ['Dialplan mode', setup.detection.mode, 'Existing PBX setup mode: automatic or guided; this does not prove the dialplan is loaded.'],
                    ].map(([label, value, help]) => <div key={label}><dt className="text-muted-foreground">{label} <HelpTooltip content={help} ariaLabel={label + ' help'}/></dt><dd className="break-all font-medium">{value}</dd></div>)}
                </dl>}
                {!detecting && setup?.journal_damaged && (
                    <section role="alert" className="space-y-2">
                        <h3 className="font-semibold">Setup journal damaged</h3>
                        {setup.manual_recovery && (
                            <RecoveryInstructions recovery={setup.manual_recovery} />
                        )}
                    </section>
                )}
                {!detecting && open && (
                    <div className="space-y-2">
                        <h3 className="font-semibold">
                            {live
                                ? busy
                                    ? 'Setup in progress'
                                    : open.operation_active === true
                                      ? 'Another setup operation is busy'
                                      : 'Checking setup operation status'
                                : open.state === 'rollback_failed'
                                  ? 'Recovery required'
                                  : 'Interrupted setup'}
                        </h3>
                        <p>Journal step: {open.step}</p>
                        <Steps steps={open.steps} />
                        {open.recovery && !result?.run.recovery && (
                            <RecoveryInstructions recovery={open.recovery} />
                        )}
                        {!live && (
                            <Button disabled={Boolean(busy)} onClick={() => void act('resolve')}>
                                Finish cleaning up
                            </Button>
                        )}
                    </div>
                )}
                {!detecting && !open && setup?.detection && (
                    <>
                        {setup.detection.already_connected && (
                            <div>
                                <h3 className="font-semibold">Already connected</h3>
                                <p>AVA will preserve the working ARI login.</p>
                            </div>
                        )}
                        <p>{setup.detection.guidance}</p>
                        {automatic && (
                            <div className="space-y-2">
                                <h3 className="font-semibold">Automatic setup</h3>
                                {!preview && (
                                    <fieldset className="space-y-2" disabled={Boolean(busy)}>
                                        <Field label="Optional test extension" help="Choose which change to include in the dialplan preview.">
                                            <Select
                                                value={extensionAction}
                                                onChange={e => setExtensionAction(e.target.value)}
                                            >
                                                <option value="keep">Keep current setup</option>
                                                <option value="set">Set an extension</option>
                                                <option value="remove">
                                                    Remove the managed extension
                                                </option>
                                            </Select>
                                        </Field>
                                        {setup.test_extensions
                                            ?.filter(route =>
                                                targetAgent
                                                    ? route.agent === targetAgent
                                                    : route.agent !== 'ava-system-phone'
                                            )
                                            .map(route => (
                                                <p key={route.number}>
                                                    Installed extension {route.number} routes to{' '}
                                                    {route.agent}.
                                                </p>
                                            ))}
                                        {extensionAction === 'set' && (
                                            <>
                                                <Field label="Extension number" help="Enter an unused number reachable from internal phones.">
                                                    <TextInput
                                                        inputMode="numeric"
                                                        maxLength={16}
                                                        value={number}
                                                        onChange={e => setNumber(e.target.value)}
                                                    />
                                                </Field>
                                                {targetAgent ? (
                                                    <p>Target agent: {targetAgent}</p>
                                                ) : (
                                                    <Field label="Target agent" help="Select the active Agent to answer this extension.">
                                                        <Select
                                                            value={agent}
                                                            onChange={e => setAgent(e.target.value)}
                                                        >
                                                            <option value="">
                                                                Choose an active agent
                                                            </option>
                                                            {agents.map(row => (
                                                                <option
                                                                    key={row.slug}
                                                                    value={row.slug}
                                                                >
                                                                    {row.display_name || row.slug}
                                                                </option>
                                                            ))}
                                                        </Select>
                                                    </Field>
                                                )}
                                                <p className="text-sm text-muted-foreground">
                                                    AVA checks the loaded internal dialplan before
                                                    applying. FreePBX extensions, ring groups,
                                                    feature codes and outbound patterns still need
                                                    verification on your installation.
                                                </p>
                                            </>
                                        )}
                                    </fieldset>
                                )}
                                {!preview && (
                                    <Button
                                        variant="secondary"
                                        disabled={
                                            Boolean(busy) ||
                                            !validExtension ||
                                            Boolean(targetAgent && extensionAction === 'keep')
                                        }
                                        onClick={() => {
                                            setReviewUndo(false);
                                            void act('plan');
                                        }}
                                    >
                                        Preview changes
                                    </Button>
                                )}
                                {preview && (
                                    <>
                                        <p>
                                            Review the target files and masked credentials before
                                            applying.
                                        </p>
                                        {preview.plan.targets.map(t => (
                                            <article key={t.target} className="space-y-1">
                                                <h4 className="break-all font-medium">{t.path}</h4>
                                                {t.warnings.map(w => (
                                                    <p key={w}>{w}</p>
                                                ))}
                                                <pre className={codeStyle}>{t.masked_preview}</pre>
                                                {t.masked_diff && (
                                                    <details>
                                                        <summary>Show changes</summary>
                                                        <pre className={codeStyle}>
                                                            {t.masked_diff}
                                                        </pre>
                                                    </details>
                                                )}
                                            </article>
                                        ))}
                                        {preview.plan.status === 'already_up_to_date' ? (
                                            <p>Already up to date</p>
                                        ) : (
                                            <>
                                                {preview.plan.targets.some(
                                                    t => t.needs_decision
                                                ) && (
                                                    <Consent
                                                        label="Replace the edited AVA block"
                                                        help="This replaces the operator edits shown in the reviewed managed block."
                                                        checked={replace}
                                                        onChange={setReplace}
                                                    />
                                                )}
                                                <Consent
                                                    label="I approve these changes"
                                                    help="Apply only the reviewed plan to this Asterisk installation."
                                                    checked={consent}
                                                    onChange={setConsent}
                                                />
                                                <Button
                                                    disabled={
                                                        Boolean(busy) ||
                                                        !consent ||
                                                        (preview.plan.targets.some(
                                                            t => t.needs_decision
                                                        ) &&
                                                            !replace)
                                                    }
                                                    onClick={() => void act('apply')}
                                                >
                                                    Apply changes
                                                </Button>
                                            </>
                                        )}
                                    </>
                                )}
                            </div>
                        )}
                        {guided && (
                            <div className="space-y-2">
                                <h3 className="font-semibold">Guided setup</h3>
                                {systemPhone && phoneDialplan && (
                                    <div className="space-y-2">
                                        <p>Choose an unused number in your internal dialplan. Check for an existing
                                            ava-system-phone context and extension before adding these lines.
                                            Keep the route private to internal callers.</p>
                                        <Field label="Unused internal extension" help="Use a numeric extension in your internal calling context.">
                                            <TextInput inputMode="numeric" maxLength={16} value={number}
                                                onChange={e => {setNumber(e.target.value); setCopyNotice('');}} />
                                        </Field>
                                        <pre className={codeStyle}>{phoneDialplan}</pre>
                                        <Button variant="secondary" disabled={!/^[0-9]{1,16}$/.test(number)}
                                            onClick={() => void copyPhoneDialplan()}>Copy dialplan</Button>
                                        {copyNotice && <p role="status">{copyNotice}</p>}
                                        <p>Merge the extension into your existing internal context. On plain Asterisk,
                                            use a context reachable from your internal phones. Reload the dialplan
                                            and verify the installed route on the PBX.</p>
                                    </div>
                                )}
                                {!systemPhone && <section aria-label="Guided PBX instructions" className="prose prose-sm max-w-none">
                                    <ReactMarkdown>{guidedSetup}</ReactMarkdown>
                                </section>}
                                {!systemPhone && setup.guided_credentials && <p>{setup.guided_credentials}</p>}
                                {!systemPhone && setup.guided_files?.map(file => (
                                    <article key={file.path}>
                                        <h4 className="break-all font-medium">{file.path}</h4>
                                        <p>{file.instruction}</p>
                                        <pre className={codeStyle}>{file.text}</pre>
                                    </article>
                                ))}
                                <Button
                                    variant="secondary"
                                    disabled={Boolean(busy)}
                                    onClick={refresh}
                                >
                                    Verify
                                </Button>
                            </div>
                        )}
                        {location === 'asterisk' &&
                            !targetAgent &&
                            !preview &&
                            Boolean(setup.undo_targets?.length && setup.undo_proof) && (
                                <div className="space-y-2">
                                    {!reviewUndo ? (
                                        <Button
                                            variant="secondary"
                                            disabled={Boolean(busy)}
                                            onClick={() => {
                                                setReviewUndo(true);
                                                setUndoConsent(false);
                                            }}
                                        >
                                            Review undo
                                        </Button>
                                    ) : (
                                        <>
                                            <p>
                                                Undo removes recorded AVA-managed changes from these
                                                targets. Other content is preserved.
                                            </p>
                                            <ul>
                                                {setup.undo_targets?.map(t => (
                                                    <li key={t.target} className="break-all">
                                                        {t.path}
                                                    </li>
                                                ))}
                                            </ul>
                                            <Consent
                                                label="I approve removing these changes"
                                                help="This approval applies to this list of recorded targets."
                                                checked={undoConsent}
                                                onChange={setUndoConsent}
                                            />
                                            <Button
                                                variant="danger"
                                                disabled={Boolean(busy) || !undoConsent}
                                                onClick={() => void act('undo')}
                                            >
                                                Undo recorded changes
                                            </Button>
                                            <Button
                                                variant="ghost"
                                                onClick={() => {
                                                    setReviewUndo(false);
                                                    setUndoConsent(false);
                                                }}
                                            >
                                                Cancel undo
                                            </Button>
                                        </>
                                    )}
                                </div>
                            )}
                    </>
                )}
                {busy && (
                    <p role="status">
                        {busy === 'plan'
                            ? 'Preparing preview…'
                            : 'Waiting for the recorded operation result…'}
                    </p>
                )}
                {result && <Result {...result} />}
            </section>
            {!targetAgent && !detecting && setup?.detection && !open && !busy && <AgentRouteTest />}
        </>
    );
}

export type SetupStatusControls = {
    registerRun: (run: () => Promise<void>) => void;
    onProgress: (progress: string) => void;
    onReport: (report: Report | null) => void;
};

export default function SetupPanel({
    location,
    canManage,
    onBusyChange,
    onOperation,
    statusControls,
}: { statusControls?: SetupStatusControls; location: 'wizard' | 'asterisk'; canManage: boolean } & WizardCallbacks) {
    const [revision, setRevision] = useState(0);
    const [socket, setSocket] = useState<SocketDetection>();
    const detectionRun = useRef<() => Promise<void>>(async () => {});
    const checksRun = useRef<() => Promise<void>>(async () => {});
    const registerDetection = useCallback((run: () => Promise<void>) => { detectionRun.current = run; }, []);
    const registerChecks = useCallback((run: () => Promise<void>) => { checksRun.current = run; }, []);
    useEffect(() => {
        if (!statusControls) return;
        statusControls.registerRun(async () => {
            try {
                if (canManage) { statusControls.onProgress('Detecting Asterisk…'); await detectionRun.current(); }
                statusControls.onProgress('Checking the connection…'); await checksRun.current();
            } finally { statusControls.onProgress(''); }
        });
    }, [statusControls, canManage]);
    return (
        <div className="min-w-0 space-y-4">
            {canManage && (
                <SetupTransaction
                    location={location}
                    externalControls={Boolean(statusControls)}
                    onRegisterDetection={registerDetection}
                    onBusyChange={onBusyChange}
                    onOperation={onOperation}
                    onSocketCheck={setSocket}
                    onRefresh={() => setRevision(n => n + 1)}
                />
            )}
            <ConnectionCheckList refresh={revision} socket={canManage ? socket : undefined} externalControls={Boolean(statusControls)} onRegisterRun={registerChecks} onReport={statusControls?.onReport} />
        </div>
    );
}

export function TestExtensionSetup({
    targetAgent,
    canManage,
    systemPhone = false,
    onExtensionObserved,
}: {
    targetAgent: string;
    systemPhone?: boolean;
    onExtensionObserved?: (number: string | null) => void;
    canManage: boolean;
}) {
    if (!canManage) return null;
    return (
        <SetupTransaction
            key={targetAgent}
            location="asterisk"
            targetAgent={targetAgent}
            systemPhone={systemPhone}
            onExtensionObserved={onExtensionObserved}
            onRefresh={() => {}}
        />
    );
}
