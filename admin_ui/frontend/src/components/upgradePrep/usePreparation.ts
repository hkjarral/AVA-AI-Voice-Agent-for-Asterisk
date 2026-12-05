import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import type { PreparationReport, PreparationRecord } from './types';
import { hasKnownCodes } from './presentation';

export type Selection = { mode: 'stable' | 'main' | 'advanced'; ref: string };
const changed = 'Something changed since this check. Check again.';
const expired = 'This check has expired. Check again.';
export function preparationError(error: unknown): string {
    if (axios.isAxiosError(error) && error.response?.status === 409) {
        const detail = error.response.data?.detail;
        return typeof detail === 'string' && detail === expired ? expired : changed;
    }
    return 'The preparation result is unknown. Check again before continuing.';
}
const requestId = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
        byte.toString(16).padStart(2, '0')
    ).join('');
function validReport(value: PreparationReport): boolean {
    return (
        value?.schema_version === 2 &&
        Array.isArray(value.items) &&
        value.items.length === 7 &&
        new Set(value.items.map(item => item.id)).size === 7 &&
        value.items.every(hasKnownCodes) &&
        typeof value.can_record === 'boolean' &&
        typeof value.can_upgrade === 'boolean' &&
        Boolean(value.backup && value.target && value.record)
    );
}
export function usePreparation(selection: Selection | null) {
    const [report, setReport] = useState<PreparationReport>();
    const [status, setStatus] = useState<'initial' | 'loading' | 'available' | 'stale' | 'error'>(
        'initial'
    );
    const [message, setMessage] = useState<string | null>(null);
    const [ownBackup, setOwnBackup] = useState(false);
    const [saving, setSaving] = useState(false);
    const owner = useRef(0);
    const reads = useRef<AbortController | null>(null);
    const writes = useRef<Promise<unknown>>(Promise.resolve());
    const saveLock = useRef(false);
    const attempt = useRef<{ key: string; id: string } | null>(null);
    const selectedKey = selection ? `${selection.mode}:${selection.ref}` : '';
    const currentKey = useRef(selectedKey);
    currentKey.current = selectedKey;
    const selectionRef = useRef(selection);
    selectionRef.current = selection;
    const ownRef = useRef(ownBackup);
    ownRef.current = ownBackup;
    const check = useCallback(async (): Promise<PreparationReport | null> => {
        const selected = selectionRef.current;
        if (!selected?.ref) return null;
        const key = `${selected.mode}:${selected.ref}`;
        const token = ++owner.current;
        reads.current?.abort();
        const controller = new AbortController();
        reads.current = controller;
        const current = () =>
            owner.current === token && currentKey.current === key && !controller.signal.aborted;
        setStatus('loading');
        setMessage(null);
        try {
            // Serialize selection writes: aborting HTTP cannot undo a server write.
            const write = writes.current
                .catch(() => undefined)
                .then(() => {
                    if (!current()) return;
                    return axios.put('/api/upgrade-prep/8/selection', {
                        schema_version: 1,
                        ...selected,
                    });
                });
            writes.current = write;
            await write;
            if (!current()) return null;
            const response = await axios.get<PreparationReport>('/api/upgrade-prep/8', {
                signal: controller.signal,
            });
            if (!current()) return null;
            if (!validReport(response.data)) throw new Error('Unavailable report');
            setReport(response.data);
            setStatus('available');
            if (response.data.backup?.state === 'verified') setOwnBackup(false);
            return response.data;
        } catch (error) {
            if (current()) {
                setStatus('error');
                setMessage(preparationError(error));
            }
            return null;
        }
    }, []);
    useEffect(() => {
        owner.current++;
        reads.current?.abort();
        setOwnBackup(false);
        attempt.current = null;
        setStatus('stale');
        setMessage(null);
        if (selectedKey) void check();
        else setStatus('initial');
        return () => {
            owner.current++;
            reads.current?.abort();
        };
    }, [selectedKey, check]);
    const save = useCallback(
        async (expectedCommit?: string | null): Promise<boolean> => {
            if (saveLock.current) return false;
            saveLock.current = true;
            setSaving(true);
            const key = currentKey.current;
            const selected = selectionRef.current;
            const checked = await check();
            if (
                !checked ||
                selected !== selectionRef.current ||
                !checked.can_record ||
                !checked.generation
            ) {
                saveLock.current = false;
                setSaving(false);
                return false;
            }
            if (expectedCommit && checked.target?.commit !== expectedCommit) {
                saveLock.current = false;
                setSaving(false);
                setStatus('stale');
                setMessage(changed);
                return false;
            }
            const token = owner.current;
            const acknowledgment = checked.backup?.state === 'verified' ? false : ownRef.current;
            const attemptKey = `${key}:${checked.generation}:${acknowledgment}`;
            try {
                if (attempt.current?.key !== attemptKey)
                    attempt.current = { key: attemptKey, id: requestId() };
                const response = await axios.post<PreparationRecord>('/api/upgrade-prep/8/record', {
                    schema_version: 1,
                    generation: checked.generation,
                    own_backup_acknowledged: acknowledgment,
                    request_id: attempt.current.id,
                });
                if (selected !== selectionRef.current || token !== owner.current) return false;
                if (response.data.state !== 'valid' || !response.data.id)
                    throw new Error('Unknown record');
                setReport({ ...checked, record: response.data, can_upgrade: true });
                setMessage(
                    'Preparation saved. The update checks the server again before starting.'
                );
                return true;
            } catch (error) {
                if (selected === selectionRef.current && token === owner.current) {
                    setStatus('stale');
                    setMessage(preparationError(error));
                }
                return false;
            } finally {
                saveLock.current = false;
                setSaving(false);
            }
        },
        [check]
    );
    return {
        report,
        status,
        message,
        ownBackup,
        setOwnBackup,
        saving,
        check,
        save,
        invalidate: (error: unknown) => {
            setStatus('stale');
            setMessage(preparationError(error));
        },
    };
}
