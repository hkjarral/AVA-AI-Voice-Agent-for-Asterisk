import { useEffect, useSyncExternalStore } from 'react';
import axios from 'axios';
import { useAuth } from '../auth/AuthContext';
export type DashboardPeriod = '24h' | '7d' | '30d' | 'all';
export type CallsWindow = '30m' | '1h' | '3h' | '6h' | '12h' | '24h';
export type HistoryPeriod = 'all' | '7d' | '15d' | '30d';
export interface UiPreferences {
    dashboard?: {
        calls_window?: CallsWindow;
        outcomes_period?: DashboardPeriod;
        quality_period?: DashboardPeriod;
    };
    history?: { period?: HistoryPeriod };
    /** Shared PeriodChips choices keyed by `storageKey` (one key per page/card). */
    periods?: Record<string, DashboardPeriod>;
}
type Group = 'dashboard' | 'history' | 'periods';
const GROUPS = ['dashboard', 'history', 'periods'] as const;
const PERIOD_KEY = /^[a-z0-9][a-z0-9_.-]{0,63}$/;
interface Snapshot {
    preferences: UiPreferences;
    loading: boolean;
    error: string;
    saving: boolean;
}
interface Session {
    key: string;
    token: string | null;
    state: Snapshot;
    listeners: Set<() => void>;
    read?: Promise<void>;
    queue: Promise<void>;
    revision: number;
    started: boolean;
    unsaved?: UiPreferences;
    nextWrite: number;
    versions: Map<string, number>;
}
let session: Session | undefined;
const empty: Snapshot = { preferences: {}, loading: false, error: '', saving: false };
const noSession: Session = {
    key: '',
    token: null,
    state: empty,
    listeners: new Set(),
    queue: Promise.resolve(),
    revision: 0,
    started: true,
    nextWrite: 0,
    versions: new Map(),
};
const values = {
    calls_window: ['30m', '1h', '3h', '6h', '12h', '24h'],
    outcomes_period: ['24h', '7d', '30d', 'all'],
    quality_period: ['24h', '7d', '30d', 'all'],
    period: ['all', '7d', '15d', '30d'],
};
function parse(value: unknown): UiPreferences {
    if (!value || typeof value !== 'object' || Array.isArray(value))
        throw Error('Invalid preferences');
    const result: Record<string, Record<string, string>> = {};
    for (const group of GROUPS) {
        const item = (value as Record<string, unknown>)[group];
        if (item === undefined) continue;
        if (!item || typeof item !== 'object' || Array.isArray(item))
            throw Error('Invalid preferences');
        const fields =
            group === 'dashboard'
                ? (['calls_window', 'outcomes_period', 'quality_period'] as const)
                : group === 'history'
                  ? (['period'] as const)
                  : Object.keys(item);
        for (const field of fields) {
            const choice = (item as Record<string, unknown>)[field];
            if (choice === undefined) continue;
            const allowed = group === 'periods'
                ? PERIOD_KEY.test(field) && values.outcomes_period.includes(choice as string)
                : values[field as keyof typeof values].includes(choice as string);
            if (typeof choice !== 'string' || !allowed)
                throw Error('Invalid preferences');
            (result[group] ??= {})[field] = choice;
        }
    }
    return result as UiPreferences;
}
function merge(before: UiPreferences, patch: UiPreferences): UiPreferences {
    return {
        ...before,
        ...patch,
        ...(patch.dashboard ? { dashboard: { ...before.dashboard, ...patch.dashboard } } : {}),
        ...(patch.history ? { history: { ...before.history, ...patch.history } } : {}),
        ...(patch.periods ? { periods: { ...before.periods, ...patch.periods } } : {}),
    };
}
function withoutSaved(
    unsaved: UiPreferences | undefined,
    saved: UiPreferences
): UiPreferences | undefined {
    const remaining: UiPreferences = {};
    for (const group of GROUPS) {
        const fields = { ...unsaved?.[group] } as Record<string, string>;
        for (const key of Object.keys(saved[group] ?? {})) delete fields[key];
        if (Object.keys(fields).length) (remaining as Record<Group, Record<string, string>>)[group] = fields;
    }
    return Object.keys(remaining).length ? remaining : undefined;
}
const saveError = 'Could not save display preferences. Try again.';
function publish(entry: Session, patch: Partial<Snapshot>) {
    entry.state = { ...entry.state, ...patch };
    entry.listeners.forEach(fn => fn());
}
const config = (entry: Session) => ({
    timeout: 10_000,
    ...(entry.token ? { headers: { Authorization: `Bearer ${entry.token}` } } : {}),
});
async function load(entry: Session) {
    if (entry === noSession || entry.read) return;
    entry.started = true;
    publish(entry, { loading: true, error: entry.unsaved ? saveError : '' });
    const revision = entry.revision;
    entry.read = (async () => {
        try {
            const { data } = await axios.get('/api/ui/preferences', config(entry));
            const preferences = parse(data);
            if (session === entry && revision === entry.revision) publish(entry, { preferences });
        } catch {
            if (session === entry)
                publish(entry, { error: 'Could not load display preferences. Try again.' });
        } finally {
            entry.read = undefined;
            if (session === entry) publish(entry, { loading: false });
        }
    })();
    await entry.read;
}
export function useUiPreferences() {
    const { user, token } = useAuth();
    let entry = noSession;
    if (user?.username) {
        const key = `${user.username}\0${token ?? ''}`;
        if (session?.key !== key)
            session = {
                key,
                token: token ?? null,
                state: { preferences: {}, loading: true, error: '', saving: false },
                listeners: new Set(),
                queue: Promise.resolve(),
                revision: 0,
                started: false,
                nextWrite: 0,
                versions: new Map(),
            };
        entry = session;
    } else session = undefined;
    const state = useSyncExternalStore(
        listener => {
            entry.listeners.add(listener);
            return () => entry.listeners.delete(listener);
        },
        () => entry.state,
        () => entry.state
    );
    useEffect(() => {
        if (!entry.started) void load(entry);
    }, [entry]);
    function save(patch: UiPreferences): Promise<boolean> {
        if (entry === noSession) return Promise.resolve(false);
        const normalized = parse(patch);
        const sequence = ++entry.nextWrite;
        for (const group of GROUPS) {
            for (const key of Object.keys(normalized[group] ?? {}))
                entry.versions.set(`${group}.${key}`, sequence);
        }
        entry.unsaved = withoutSaved(entry.unsaved, normalized);
        let resolve!: (ok: boolean) => void;
        const result = new Promise<boolean>(done => {
            resolve = done;
        });
        // Writes are queued so each request starts from the last confirmed state.
        entry.queue = entry.queue.then(async () => {
            if (session !== entry) {
                resolve(false);
                return;
            }
            if (entry.read) await entry.read;
            if (session !== entry) {
                resolve(false);
                return;
            }
            entry.revision++;
            publish(entry, { saving: true, error: entry.unsaved ? saveError : '' });
            try {
                // The server merges top-level keys shallowly, so each changed group is sent whole.
                const body: UiPreferences = {};
                for (const group of GROUPS) {
                    if (normalized[group])
                        (body as Record<Group, unknown>)[group] = { ...entry.state.preferences[group], ...normalized[group] };
                }
                const { data } = await axios.put('/api/ui/preferences', body, config(entry));
                const confirmed = parse(data);
                for (const group of GROUPS) {
                    const saved = confirmed[group] as Record<string, string> | undefined;
                    if (
                        Object.entries(normalized[group] ?? {}).some(
                            ([key, value]) => saved?.[key] !== value
                        )
                    ) {
                        throw Error('Preferences were not confirmed');
                    }
                }
                if (session === entry) {
                    entry.unsaved = withoutSaved(entry.unsaved, normalized);
                    publish(entry, {
                        error: entry.unsaved ? saveError : '',
                        preferences: merge(merge(entry.state.preferences, normalized), confirmed),
                    });
                    resolve(true);
                } else resolve(false);
            } catch {
                if (session === entry) {
                    const failed: UiPreferences = {};
                    for (const group of GROUPS) {
                        const fields = Object.fromEntries(
                            Object.entries(normalized[group] ?? {}).filter(
                                ([key]) => entry.versions.get(`${group}.${key}`) === sequence
                            )
                        );
                        if (Object.keys(fields).length) (failed as Record<Group, Record<string, string>>)[group] = fields;
                    }
                    entry.unsaved = Object.keys(failed).length
                        ? merge(entry.unsaved ?? {}, failed)
                        : entry.unsaved;
                    publish(entry, { error: entry.unsaved ? saveError : '' });
                }
                resolve(false);
            } finally {
                if (session === entry) publish(entry, { saving: false });
            }
        });
        return result;
    }
    return {
        ...state,
        save,
        retry: () => {
            if (entry.unsaved) void save(entry.unsaved);
            else void load(entry);
        },
    };
}
