import { createContext, useCallback, useContext, useEffect, useMemo, useSyncExternalStore } from 'react';

type Snapshot<T> = {data: T | undefined; error: unknown; loading: boolean};
const EMPTY: Snapshot<never> = {data: undefined, error: null, loading: true};
type Entry = {
    state: Snapshot<unknown>;
    updated: number;
    listeners: Set<() => void>;
    fetcher?: () => Promise<unknown>;
    request?: Promise<void>;
    version: number;
};

/** One in-memory store per authenticated session and current grant set. */
export class QueryStore {
    private entries = new Map<string, Entry>();

    private entry(key: string): Entry {
        let row = this.entries.get(key);
        if (!row) {
            row = {state: EMPTY, updated: 0, listeners: new Set(), version: 0};
            this.entries.set(key,row);
        }
        return row;
    }

    snapshot<T>(key: string): Snapshot<T> {
        return (this.entries.get(key)?.state ?? EMPTY) as Snapshot<T>;
    }

    subscribe(key: string, fn: () => void) {
        const entry = this.entry(key);
        entry.listeners.add(fn);
        return () => { entry.listeners.delete(fn); };
    }

    fetch<T>(key: string, fetcher: () => Promise<T>, staleMs = 0): Promise<void> {
        const entry = this.entry(key);
        entry.fetcher = fetcher;
        if (entry.request) return entry.request;
        if (entry.updated && Date.now() - entry.updated < staleMs) return Promise.resolve();
        const version = entry.version;
        const current = () => this.entries.get(key) === entry && version === entry.version;
        const request = Promise.resolve().then(fetcher).then(data => {
            if (!current()) return;
            entry.updated = Date.now();
            entry.state = {data, error: null, loading: false};
        }, error => {
            if (current()) entry.state = {...entry.state, error, loading: false};
        }).finally(() => {
            if (!current()) return;
            entry.request = undefined;
            for (const changed of entry.listeners) changed();
            // Evict only idle keys. Filters, search and detail IDs can otherwise grow without bound.
            if (this.entries.size > 150) {
                for (const [candidate, old] of this.entries) {
                    if (candidate !== key && !old.listeners.size && !old.request) this.entries.delete(candidate);
                    if (this.entries.size <= 128) break;
                }
            }
        });
        entry.request = request;
        return request;
    }

    /** Background revalidation preserves freshness and joins in-flight reads.
     * Mutation invalidation below deliberately keeps its stronger semantics.
     */
    refreshStale(prefixes: readonly string[], staleMs: number) {
        for (const [key, entry] of this.entries) {
            if (!prefixes.some(prefix => prefix === key || key.startsWith(prefix + '/'))) continue;
            if (entry.listeners.size && entry.fetcher) void this.fetch(key, entry.fetcher, staleMs);
        }
    }

    invalidate(prefixes: readonly string[]) {
        for (const [key, entry] of this.entries) {
            if (!prefixes.some(prefix => prefix === key || key.startsWith(prefix + '/'))) continue;
            entry.version++;
            entry.updated = 0;
            entry.request = undefined;
            if (entry.listeners.size && entry.fetcher) void this.fetch(key, entry.fetcher);
            else this.entries.delete(key);
        }
    }

    clear() {
        const old = this.entries;
        this.entries = new Map();
        for (const entry of old.values()) {
            for (const changed of entry.listeners) changed();
        }
    }
}

export const QueryContext = createContext<QueryStore | null>(null);
export function useQueryStore() {
    const context = useContext(QueryContext);
    const local = useMemo(() => new QueryStore(), []);
    return context ?? local;
}

export function useQuery<T>(key: string, fetcher: () => Promise<T>, options: {staleMs?: number; enabled?: boolean} = {}) {
    const store = useQueryStore();
    // Bind each cached reader to its own key even when the component moves on
    // to a different call, search filter or page before an invalidation.
    const reader = useMemo(() => ({fetch: fetcher}), [store, key]);
    reader.fetch = fetcher;
    const latest = useCallback(() => reader.fetch(), [reader]);
    const enabled = options.enabled !== false;
    const subscribe = useCallback((notify: () => void) => enabled ? store.subscribe(key,notify) : () => {}, [store,key,enabled]);
    const snapshot = useCallback(() => enabled ? store.snapshot<T>(key) : EMPTY, [store,key,enabled]);
    const state = useSyncExternalStore(subscribe,snapshot,snapshot);
    useEffect(() => {
        if (enabled) void store.fetch(key,latest,options.staleMs);
    }, [store,key,latest,options.staleMs,enabled]);
    const refetch = useCallback(() => enabled ? store.fetch(key,latest) : Promise.resolve(), [store,key,latest,enabled]);
    return {...state, refetch};
}
