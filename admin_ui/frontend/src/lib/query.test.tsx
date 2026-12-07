// @vitest-environment jsdom
import { act, renderHook, waitFor } from '@testing-library/react';
import { createElement, type PropsWithChildren } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { QueryContext, QueryStore, useQuery } from './query';

function setup() {
    const store = new QueryStore();
    const wrapper = ({children}: PropsWithChildren) => createElement(QueryContext.Provider, {value: store}, children);
    return {store, wrapper};
}

describe('page queries', () => {
    it('coalesces concurrent requests and renders a cached value while revalidating', async () => {
        const {wrapper} = setup();
        let finish!: (value: number) => void;
        const fetcher = vi.fn(() => new Promise<number>(resolve => { finish = resolve; }));
        const a = renderHook(() => useQuery('calls', fetcher), {wrapper});
        const b = renderHook(() => useQuery('calls', fetcher), {wrapper});
        await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
        await act(async () => finish(3));
        expect(b.result.current.data).toBe(3);
        a.unmount(); b.unmount();
        const next = renderHook(() => useQuery('calls', fetcher), {wrapper});
        expect(next.result.current.data).toBe(3);
        expect(next.result.current.loading).toBe(false);
        await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
    });
    it('keeps last good data on failure and refreshes on named invalidation', async () => {
        const {store,wrapper} = setup();
        const fetcher = vi.fn().mockResolvedValueOnce('first').mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce('next');
        const {result} = renderHook(() => useQuery('agents/list',fetcher), {wrapper});
        await waitFor(() => expect(result.current.data).toBe('first'));
        await act(async () => result.current.refetch());
        expect(result.current.error).toBeTruthy();
        expect(result.current.data).toBe('first');
        act(() => store.invalidate(['agents']));
        await waitFor(() => expect(result.current.data).toBe('next'));
        expect(result.current.error).toBeNull();
    });
    it('never publishes a late result after its store or key has been cleared', async () => {
        const {store,wrapper} = setup();
        let finish!: (value: string) => void;
        const fetcher = () => new Promise<string>(resolve => { finish=resolve; });
        const {result,unmount} = renderHook(() => useQuery('identity',fetcher), {wrapper});
        await waitFor(() => expect(finish).toBeDefined());
        unmount();
        store.clear();
        await act(async () => finish('private'));
        expect(result.current.data).toBeUndefined();
        expect(store.snapshot('identity').data).toBeUndefined();
    });
});
