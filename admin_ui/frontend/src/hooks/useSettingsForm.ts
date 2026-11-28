import axios from 'axios';
import {useCallback, useEffect, useLayoutEffect, useRef, useState, type SetStateAction} from 'react';
import {useQueryStore} from '../lib/query';
import {registerSettingsDraft} from './settingsNavigation';

export type RevisionReceipt = {rev: number; target: string; group_id?: string | null};
export type SaveResult = {revision?: number; revisions?: RevisionReceipt[]; history?: 'unavailable'; applyPlan?: {steps: {kind: 'hot_reload' | 'restart'; target: string; waitsForCalls?: boolean}[]}};
export interface FormOptions<T> {
    load: () => Promise<T>;
    initial?: () => T | undefined;
    canSave?: (value: T) => boolean;
    beforeSave?: (value: T) => Promise<boolean>;
    acceptedValue?: (submitted:T, result:SaveResult | void) => T;
    preparing?: boolean;
    /** A focused child may hold an edit until blur. Guard navigation and allow the save shortcut. */
    uncommitted?: boolean;
    active?: boolean;
    /** Opt in only when URL tabs/sections retain this mounted draft. */
    preservesSectionNavigation?: boolean;
    save: (value: T) => Promise<SaveResult | void>;
    equals?: (left: T, right: T) => boolean;
    invalidate?: readonly string[];
}
export function equalSettings<T>(left: T,right: T): boolean {
    if (Object.is(left,right)) return true;
    if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
    if (left instanceof Date || right instanceof Date) return left instanceof Date && right instanceof Date && left.getTime() === right.getTime();
    if (Array.isArray(left) !== Array.isArray(right)) return false;
    const a = left as Record<string, unknown>, b = right as Record<string, unknown>;
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every(k => Object.prototype.hasOwnProperty.call(b,k) && equalSettings(a[k], b[k]));
}

/** Own a draft and the last value accepted by the server for this mounted editor. */
export function useSettingsForm<T>(options: FormOptions<T>) {
    const handlers = useRef(options);
    handlers.current = options;
    const store = useQueryStore();
    const [initial] = useState<T | undefined>(() => options.initial?.());
    const [value, update] = useState<T | undefined>(initial);
    const [baseline, remember] = useState<T | undefined>(initial);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<unknown>(null);
    const [lastResult, setLastResult] = useState<SaveResult>();
    const [loading, setLoading] = useState(initial === undefined);
    const writing = useRef(false);
    const mounted = useRef(false);
    const epoch = useRef(0);
    const latestValue = useRef(value);
    latestValue.current=value;
    const dirty = baseline !== undefined && value !== undefined && !(options.equals ?? equalSettings)(baseline, value);
    const pending = useRef(false);
    pending.current = options.active !== false && (dirty || saving || !!options.preparing || !!options.uncommitted);
    const reload = useCallback(async () => {
        const attempt = ++epoch.current;
        setLoading(true);
        try {
            const result = await handlers.current.load();
            if (mounted.current && attempt === epoch.current) {
                remember(result); update(result); setError(null); setLastResult(undefined);
            }
        } catch (reason) {
            if (mounted.current && attempt === epoch.current) setError(reason);
        } finally {
            if (mounted.current && attempt === epoch.current) setLoading(false);
        }
    }, []);
    useEffect(() => {
        mounted.current=true;
        if (initial === undefined) void reload();
        return () => { mounted.current=false; epoch.current++; };
    }, [initial, reload]);
    const setValue = useCallback((change: SetStateAction<T>) => {
        update(old => typeof change === 'function' ? (change as (previous:T)=>T)(old as T) : change);
        setLastResult(undefined);
    }, []);
    const begin = useCallback((next:T) => {
        ++epoch.current;
        latestValue.current = next;
        remember(next); update(next); setError(null); setLastResult(undefined); setLoading(false);
    }, []);
    const reset = useCallback(() => { update(baseline); setError(null); setLastResult(undefined); }, [baseline]);
    const save = useCallback(async () => {
        const submitted=latestValue.current;
        if (writing.current || handlers.current.preparing || submitted === undefined || handlers.current.canSave?.(submitted) === false) return;
        const attempt = epoch.current;
        writing.current=true; setSaving(true); setError(null);
        try {
            const handler = handlers.current;
            if (handler.beforeSave && !(await handler.beforeSave(submitted))) return;
            if (!mounted.current || attempt !== epoch.current) return;
            const response = await handler.save(submitted);
            const accepted = handler.acceptedValue?.(submitted, response) ?? submitted;
            store.invalidate(handler.invalidate ?? []);
            if (mounted.current && attempt === epoch.current) {
                remember(accepted);
                if (latestValue.current === submitted) update(accepted);
                setLastResult(response ?? {});
            }
            return response;
        } catch (reason) {
            if (mounted.current && attempt === epoch.current) {
                setError(axios.isAxiosError?.(reason)
                    ? new Error('Could not save settings. Check the connection and try again.')
                    : reason);
            }
        } finally {
            writing.current=false;
            if (mounted.current) setSaving(false);
        }
    }, [store]);
    const key = useRef(Symbol());
    useLayoutEffect(() => options.active === false ? undefined : registerSettingsDraft(key.current,
        {pending: () => pending.current, writing: () => writing.current, preservesSectionNavigation: options.preservesSectionNavigation}), [options.active, options.preservesSectionNavigation]);
    useEffect(() => {
        const warn = (event: BeforeUnloadEvent) => {if (pending.current) {event.preventDefault(); event.returnValue='';}};
        const shortcut = (event: KeyboardEvent) => {
            if (handlers.current.active !== false && (event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='s' && !event.defaultPrevented) {
                event.preventDefault();
                if (pending.current) void save();
            }
        };
        window.addEventListener('beforeunload',warn);
        window.addEventListener('keydown',shortcut);
        return () => {window.removeEventListener('beforeunload',warn);window.removeEventListener('keydown',shortcut);};
    }, [save]);
    return {value, begin, savedValue:baseline, setValue, dirty, saving, loading, error, save, reset, reload, lastResult};
}
