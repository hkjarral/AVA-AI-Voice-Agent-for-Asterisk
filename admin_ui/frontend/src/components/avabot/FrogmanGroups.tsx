import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { useSettingsForm } from '../../hooks/useSettingsForm';
import { Button, Toggle } from '../ui';
import { SaveBar } from '../ui/SaveBar';

const api = '/api/frogman';
const labels = {
    inventory_counts: 'Configuration counts',
    extension_directory: 'Extension directory',
    trunk_directory: 'Phone-line directory',
    ring_groups: 'Ring groups',
    modules: 'FreePBX modules',
};
type GroupId = keyof typeof labels;
const ids = Object.keys(labels) as GroupId[];
type Group = { id: GroupId; tool_count: number; enabled: boolean; requires_root: false };
type Snapshot = { version: number; connection_version: number; groups: Group[]; connectionReady: boolean };
type Props = {
    canManage: boolean;
    connectionVersion?: number;
    blocked?: boolean;
    onRevision?: (groupVersion: number, connectionVersion: number, ringGroupsEnabled: boolean) => void;
};
const invalid = () => new Error('AVA could not verify the saved read groups or connection version. Reload groups before making a choice.');
const integer = (value: unknown): value is number => Number.isSafeInteger(value) && Number(value) > 0;

function parseGroups(value: unknown): Omit<Snapshot, 'connectionReady'> {
    const row = value as Partial<Snapshot> | null;
    if (!row || !integer(row.version) || !integer(row.connection_version) || !Array.isArray(row.groups) || row.groups.length !== ids.length)
        throw invalid();
    const found = new Map<GroupId, Group>();
    for (const value of row.groups) {
        const group = value as Partial<Group> | null;
        if (!group || typeof group.id !== 'string' || !Object.prototype.hasOwnProperty.call(labels, group.id) || found.has(group.id as GroupId) ||
            !integer(group.tool_count) || group.tool_count > 500 || typeof group.enabled !== 'boolean' || group.requires_root !== false)
            throw invalid();
        // Only reviewed local labels are rendered. Extra remote fields are not
        // retained, including descriptions, credentials or instructions.
        found.set(group.id as GroupId, { id: group.id as GroupId, tool_count: group.tool_count, enabled: group.enabled, requires_root: false });
    }
    return { version: row.version, connection_version: row.connection_version, groups: ids.map(id => found.get(id)!) };
}

function parseConnection(value: unknown) {
    const row = value as { version?: unknown; enabled?: unknown; origin?: unknown; token_set?: unknown } | null;
    if (!row || !integer(row.version) || typeof row.enabled !== 'boolean' || typeof row.token_set !== 'boolean' || typeof row.origin !== 'string' || row.origin.length > 512)
        throw invalid();
    let origin = false;
    if (row.origin) {
        try {
            const url = new URL(row.origin);
            origin = url.protocol === 'https:' && !url.username && !url.password && !url.search && !url.hash && url.pathname === '/';
        } catch { throw invalid(); }
        if (!origin) throw invalid();
    }
    // Do not keep the origin or any unexpected token in this component.
    return { version: row.version, ready: row.enabled && row.token_set && origin };
}

function failure(reason: unknown) {
    const status = (reason as { response?: { status?: unknown } })?.response?.status;
    if (status === 403) return new Error('Your permission changed. Use a current named administrator session and reload groups.');
    if (status === 409) return new Error('Group or connection settings changed. Reload groups before saving again.');
    if (status === 400) return new Error('Enable and save a complete Frogman connection first, then reload groups.');
    if (status === 404) return new Error('This Core does not advertise reviewed Frogman groups yet. No group switches can be offered by this screen.');
    if (status === 503) return new Error('Private group settings are unavailable. Ask the installation administrator to check Core storage, then reload groups.');
    return new Error('AVA could not confirm the group settings. Reload groups before trying another save.');
}

export default function FrogmanGroups({ canManage, connectionVersion, blocked = false, onRevision }: Props) {
    const scope = useRef({ canManage, connectionVersion, epoch: 0 });
    if (scope.current.canManage !== canManage || !Object.is(scope.current.connectionVersion, connectionVersion))
        scope.current = { canManage, connectionVersion, epoch: scope.current.epoch + 1 };
    const blockedNow = useRef(blocked);
    blockedNow.current = blocked;
    const callback = useRef(onRevision);
    callback.current = onRevision;
    const mounted = useRef(true);
    const reading = useRef<AbortController | null>(null);
    const accepted = useRef<Snapshot | null>(null);
    const acceptedEpoch = useRef(-1);
    const [loadedEpoch, setLoadedEpoch] = useState(-1);
    const [needsReload, setNeedsReload] = useState(false);
    const form = useSettingsForm<Snapshot>({
        active: canManage,
        load: async () => {
            if (!scope.current.canManage || blockedNow.current) throw new Error('Finish the connection settings before loading groups.');
            const epoch = scope.current.epoch;
            setLoadedEpoch(-1);
            reading.current?.abort();
            const request = new AbortController();
            reading.current = request;
            try {
                const [groups, settings] = await Promise.all([
                    axios.get(api + '/groups', { signal: request.signal, timeout: 10000 }),
                    axios.get(api + '/settings', { signal: request.signal, timeout: 10000 }),
                ]);
                const next = parseGroups(groups.data);
                const connection = parseConnection(settings.data);
                if (next.connection_version !== connection.version ||
                    connectionVersion !== undefined && next.connection_version !== connectionVersion)
                    throw invalid();
                if (!mounted.current || request.signal.aborted || epoch !== scope.current.epoch || !scope.current.canManage)
                    throw invalid();
                const value = { ...next, connectionReady: connection.ready };
                accepted.current = value;
                acceptedEpoch.current = epoch;
                setLoadedEpoch(epoch);
                setNeedsReload(false);
                if (!blockedNow.current) callback.current?.(value.version, value.connection_version, value.groups.some(group => group.id === 'ring_groups' && group.enabled));
                return value;
            } catch (reason) {
                if (reason instanceof Error && reason.message === invalid().message) throw reason;
                throw failure(reason);
            }
        },
        canSave: value => scope.current.canManage && !blockedNow.current && !needsReload &&
            loadedEpoch === scope.current.epoch && value.connectionReady,
        save: async value => {
            const epoch = scope.current.epoch;
            if (!scope.current.canManage || blockedNow.current || needsReload || !value.connectionReady || loadedEpoch !== epoch)
                throw invalid();
            const enabled = Object.fromEntries(value.groups.map(group => [group.id, group.enabled]));
            try {
                const response = await axios.put(api + '/groups', {
                    expected: value.version, connection_version: value.connection_version, enabled,
                }, { timeout: 10000 });
                const next = parseGroups(response.data);
                if (next.version !== value.version + 1 || next.connection_version !== value.connection_version ||
                    next.groups.some(group => group.enabled !== enabled[group.id] || group.tool_count !== value.groups.find(row => row.id === group.id)?.tool_count) ||
                    !mounted.current || epoch !== scope.current.epoch || !scope.current.canManage || blockedNow.current)
                    throw invalid();
                accepted.current = { ...next, connectionReady: value.connectionReady };
                callback.current?.(next.version, next.connection_version, next.groups.some(group => group.id === 'ring_groups' && group.enabled));
                return {};
            } catch (reason) {
                if (mounted.current && epoch === scope.current.epoch) setNeedsReload(true);
                if (reason instanceof Error && reason.message === invalid().message) throw reason;
                throw failure(reason);
            }
        },
        acceptedValue: submitted => accepted.current ?? submitted,
    });
    const reload = form.reload;
    const previous = useRef({ canManage, connectionVersion, blocked });
    useEffect(() => {
        mounted.current = true;
        const changed = previous.current.canManage !== canManage || !Object.is(previous.current.connectionVersion, connectionVersion);
        const released = previous.current.blocked && !blocked;
        previous.current = { canManage, connectionVersion, blocked };
        if ((changed || released && (accepted.current === null || acceptedEpoch.current !== scope.current.epoch)) && canManage && !blocked) void reload();
        return () => { reading.current?.abort(); };
    }, [canManage, connectionVersion, blocked, reload]);
    useEffect(() => () => { mounted.current = false; reading.current?.abort(); }, []);

    const current = form.value && loadedEpoch === scope.current.epoch ? form.value : undefined;
    const disabled = blocked || needsReload || form.saving || form.loading || !current?.connectionReady;
    return <section aria-label="Frogman read-only groups" className="min-w-0 max-w-full space-y-4 rounded-lg border border-border p-4">
        <div className="space-y-2">
            <h3 className="font-semibold">Frogman read-only groups</h3>
            <p className="text-sm text-muted-foreground">Choose the information AVA may read from FreePBX. These switches do not change the PBX or place calls.</p>
            <p className="text-sm text-muted-foreground">Your Frogman token must allow the selected reads. Changing the address, token or certificate turns all groups off; review and save your choices again.</p>
        </div>
        {!canManage ? <p className="text-sm text-muted-foreground">Use a current named administrator with configuration-read and approval permission to manage these groups.</p> : <>
            {blocked && <p role="status" className="text-sm text-muted-foreground">Finish saving or resetting the connection settings before changing groups. Your existing group draft is preserved.</p>}
            {form.loading && !blocked && <p role="status" className="text-sm text-muted-foreground">Loading current group choices…</p>}
            {!current && !form.loading && !blocked && form.error && <p role="alert" className="text-sm text-danger">{form.error instanceof Error ? form.error.message : 'Could not read current groups.'}</p>}
            {current && !form.loading && <>
                {!current.connectionReady && <p className="text-sm text-muted-foreground">Enable and save a complete Frogman connection before enabling read groups.</p>}
                <div className="space-y-3">
                    {current.groups.map(group => <div key={group.id} className="flex items-center gap-1"><label key={group.id} className="flex min-w-0 items-start justify-between gap-3">
                        <span className="min-w-0 break-words text-sm"><span className="block font-medium">{labels[group.id]}</span><span className="block text-muted-foreground">{group.tool_count} reviewed {group.tool_count === 1 ? 'tool' : 'tools'}</span></span>
                        <Toggle aria-label={'Enable ' + labels[group.id]} checked={group.enabled} disabled={disabled}
                            onChange={event => form.setValue(previous => ({ ...previous, groups: previous.groups.map(row => row.id === group.id ? { ...row, enabled: event.target.checked } : row) }))} />
                    </label><HelpTooltip content="Allow the reviewed read tools in this group. Save a complete connection before enabling groups."/></div>)}
                </div>
                {needsReload && <p className="text-sm text-muted-foreground">Read the current saved choices with Reload groups before another save.</p>}
                <SaveBar dirty={form.dirty} saving={form.saving} disabled={disabled} error={form.error} lastResult={form.lastResult}
                    onSave={() => void form.save()} onReset={form.reset} applyHint="Applies immediately" />
            </>}
            <Button variant="secondary" disabled={blocked || form.loading || form.saving} onClick={() => void form.reload()}>Reload groups</Button>
            <p className="text-xs text-muted-foreground">Reload discards unsaved group choices. A tool count shows the supported types of read, not whether a phone is reachable.</p>
        </>}
    </section>;
}
