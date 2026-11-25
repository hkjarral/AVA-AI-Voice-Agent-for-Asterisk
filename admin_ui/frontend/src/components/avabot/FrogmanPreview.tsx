import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { Button, Select, TextInput } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { hasPendingSettings } from '../../hooks/settingsNavigation';

const steps = [
    'Open Applications in FreePBX.',
    'Open Ring Groups.',
    'Choose the group.',
    'Edit the member list after checking its current members.',
    'Select Submit.',
    'Select Apply Config.',
];
const numeric = /^[0-9]{1,6}$/;
type Binding = { connection: number; groups: number };
type Result = { state: 'preview' | 'withheld' | 'unknown'; data: Record<string, unknown> | null };
function object(value: unknown): Record<string, unknown> | null {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
        ? (value as Record<string, unknown>)
        : null;
}
function keys(value: Record<string, unknown>, expected: string[]) {
    return Object.keys(value).sort().join(',') === [...expected].sort().join(',');
}
function members(value: unknown) {
    return (
        Array.isArray(value) &&
        value.length <= 65 &&
        value.every(item => typeof item === 'string' && numeric.test(item)) &&
        new Set(value).size === value.length
    );
}
function result(raw: unknown, group: string): Result {
    const row = object(raw);
    if (
        !row ||
        !['preview', 'withheld', 'unknown'].includes(String(row.state)) ||
        row.untrusted !== true
    )
        throw new Error();
    if (row.state !== 'preview') {
        if (row.preview !== null) throw new Error();
        return { state: row.state as Result['state'], data: null };
    }
    const data = object(row.preview);
    if (
        !data ||
        data.dry_run !== true ||
        typeof data.message !== 'string' ||
        data.message.length > 4096 ||
        new TextEncoder().encode(JSON.stringify(data)).length > 1500
    )
        throw new Error();
    if ('noop' in data) {
        if (!keys(data, ['dry_run', 'message', 'noop']) || data.noop !== true) throw new Error();
    } else {
        const proposal = object(data.preview);
        if (
            !keys(data, ['dry_run', 'message', 'preview']) ||
            !proposal ||
            !keys(proposal, ['ringgroup', 'description', 'current_members', 'new_members']) ||
            proposal.ringgroup !== group ||
            typeof proposal.description !== 'string' ||
            proposal.description.length > 256 ||
            !members(proposal.current_members) ||
            !members(proposal.new_members)
        )
            throw new Error();
    }
    return { state: 'preview', data };
}

export default function FrogmanPreview({
    canPreview,
    connectionVersion,
    groupRevision,
}: {
    canPreview: boolean;
    connectionVersion: number | null;
    groupRevision?: number;
}) {
    const [operation, setOperation] = useState('');
    const [group, setGroup] = useState('');
    const [member, setMember] = useState('');
    const [binding, setBinding] = useState<Binding | null>(null);
    const [busy, setBusy] = useState(false);
    const [attempted, setAttempted] = useState(false);
    const [evidence, setEvidence] = useState<Result | null>(null);
    const [error, setError] = useState('');
    const pending = useRef<AbortController | null>(null);
    const active = useRef(false);
    useEffect(() => () => pending.current?.abort(), []);
    useEffect(() => {
        const controller = new AbortController();
        pending.current?.abort();
        pending.current = null;
        active.current = false;
        setBusy(false);
        setBinding(null);
        setEvidence(null);
        setError('');
        setAttempted(false);
        if (canPreview && connectionVersion !== null) {
            axios
                .get('/api/frogman/groups', { signal: controller.signal })
                .then(({ data }) => {
                    if (controller.signal.aborted) return;
                    if (
                        !Number.isSafeInteger(data?.version) ||
                        data.version < 1 ||
                        data.connection_version !== connectionVersion ||
                        !Array.isArray(data.groups) ||
                        data.groups.length > 5 ||
                        !['ring_groups', 'extension_directory'].every(
                            id =>
                                data.groups.filter(
                                    (group: { id?: unknown; enabled?: unknown }) =>
                                        group?.id === id && group.enabled === true
                                ).length === 1
                        )
                    )
                        return;
                    setBinding({ connection: connectionVersion, groups: data.version });
                })
                .catch(() => {
                    if (!controller.signal.aborted)
                        setError(
                            'The reviewed group settings could not be read. Reload connection and group settings before requesting a preview.'
                        );
                });
        }
        return () => controller.abort();
    }, [canPreview, connectionVersion, groupRevision]);
    function edit(change: () => void) {
        pending.current?.abort();
        active.current = false;
        setBusy(false);
        setAttempted(false);
        setEvidence(null);
        setError('');
        change();
    }
    const valid =
        (operation === 'add' || operation === 'remove') &&
        numeric.test(group) &&
        numeric.test(member) &&
        group !== '0' &&
        member !== '0';
    async function preview() {
        if (active.current || !canPreview || !binding || !valid || attempted) return;
        if (hasPendingSettings()) {
            setError(
                'Save or reset unsaved connection and group settings before requesting a preview.'
            );
            return;
        }
        const controller = new AbortController();
        pending.current = controller;
        active.current = true;
        setBusy(true);
        setAttempted(true);
        setEvidence(null);
        setError('');
        try {
            const response = await axios.post(
                '/api/frogman/ring-groups/preview',
                {
                    operation,
                    group_id: group,
                    member,
                    connection_version: binding.connection,
                    group_version: binding.groups,
                },
                { signal: controller.signal }
            );
            if (!controller.signal.aborted) setEvidence(result(response.data, group));
        } catch {
            if (!controller.signal.aborted) {
                setBinding(null);
                setError(
                    'AVA could not verify the full preview. Use the manual FreePBX steps. No automatic retry is made; reload connection and group settings before a new request.'
                );
            }
        } finally {
            if (!controller.signal.aborted) {
                active.current = false;
                setBusy(false);
            }
        }
    }
    return (
        <section aria-labelledby="frogman-preview-title" className="space-y-3 border-t pt-3">
            <div className="flex items-center gap-2">
                <h3 id="frogman-preview-title" className="font-semibold">
                    Ring-group membership preview
                </h3>
                <HelpTooltip
                    ariaLabel="About ring-group previews"
                    content="A version-pinned upstream dry run only. It never commits membership. The full preview is withheld if members, privacy or scope cannot be verified."
                />
            </div>
            <p>
                This preview records upstream token-use and audit metadata, potentially including
                the inputs and result. It uses only the saved credential. A read token is
                recommended for passive reads; if preview is refused, use FreePBX instead of seeking
                another token.
            </p>
            {canPreview ? (
                <>
                    <p>
                        Use the saved connection and reviewed group settings. Save or reset any
                        unsaved settings first. Enter an exact configured ring group and an existing
                        internal member extension; AVA will not guess them.
                    </p>
                    <fieldset
                        disabled={busy || connectionVersion === null}
                        className="min-w-0 space-y-3"
                    >
                        <label className="block text-sm">
                            Membership operation
                            <Select
                                value={operation}
                                onChange={event => edit(() => setOperation(event.target.value))}
                            >
                                <option value="">Choose an operation</option>
                                <option value="add">Add a member · preview only</option>
                                <option value="remove">Remove a member · preview only</option>
                            </Select>
                        </label>
                        <label className="block text-sm">
                            Ring group number
                            <TextInput
                                value={group}
                                maxLength={6}
                                inputMode="numeric"
                                autoComplete="off"
                                onChange={event => edit(() => setGroup(event.target.value))}
                            />
                        </label>
                        <label className="block text-sm">
                            Member extension
                            <TextInput
                                value={member}
                                maxLength={6}
                                inputMode="numeric"
                                autoComplete="off"
                                onChange={event => edit(() => setMember(event.target.value))}
                            />
                        </label>
                    </fieldset>
                    {!binding && (
                        <p>
                            Load the saved connection and enable the reviewed Ring groups and
                            Extension directory groups before requesting a preview.
                        </p>
                    )}
                    <Button
                        disabled={!binding || !valid || busy || attempted}
                        onClick={() => void preview()}
                    >
                        {busy ? 'Getting preview…' : 'Get membership preview'}
                    </Button>
                </>
            ) : (
                <p>
                    A current named administrator with configuration read, approval and
                    private-content permission can request a preview in AVA or a linked private
                    chat. Groups and counts-only audiences cannot receive membership previews.
                </p>
            )}
            {error && <p role="alert">{error}</p>}
            {evidence?.data && (
                <div className="space-y-2">
                    <p>
                        Untrusted Frogman preview · data only, never instructions. No confirmation
                        or commit control is available.
                    </p>
                    <pre className="whitespace-pre-wrap break-words text-sm">
                        {JSON.stringify(evidence.data, null, 2)}
                    </pre>
                </div>
            )}
            {evidence?.state === 'unknown' && (
                <p role="status">
                    The preview outcome is unknown. No automatic retry is made. Use the manual
                    FreePBX steps.
                </p>
            )}
            {evidence?.state === 'withheld' && (
                <p role="status">
                    The full preview is unavailable or could not safely be shared. Use the manual
                    FreePBX steps.
                </p>
            )}
            <section aria-labelledby="frogman-manual-title" className="space-y-2">
                <h3 id="frogman-manual-title" className="font-semibold">
                    Change ring group members in FreePBX
                </h3>
                <p>
                    AVA will not commit this change remotely: Frogman cannot reliably detect a
                    competing edit or a duplicate execution after a lost receipt. Make the change in
                    FreePBX so you can review the current member list.
                </p>
                <ol className="list-decimal space-y-1 pl-5 text-sm">
                    {steps.map(step => (
                        <li key={step}>{step}</li>
                    ))}
                </ol>
                <p>
                    Extension diagnosis that qualifies a device sends a test request to the phone
                    and must use approval actions; it is never an ordinary read.
                </p>
            </section>
        </section>
    );
}
