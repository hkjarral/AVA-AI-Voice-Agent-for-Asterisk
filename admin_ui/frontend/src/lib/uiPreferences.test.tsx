// @vitest-environment jsdom
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { useUiPreferences } from './uiPreferences';
vi.mock('axios');
const auth = vi.hoisted(() => ({ user: { username: '5550101' }, token: 'synthetic-session-1' }));
vi.mock('../auth/AuthContext', () => ({ useAuth: () => auth }));
beforeEach(() => {
    vi.resetAllMocks();
    auth.token += 'x';
    vi.mocked(axios.get).mockResolvedValue({ data: {} });
});
it('merges queued writes without losing independent card or History choices', async () => {
    vi.mocked(axios.put).mockImplementation(async (_url, patch) => ({ data: patch }));
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
        await Promise.all([
            result.current.save({ dashboard: { quality_period: '7d' } }),
            result.current.save({ history: { period: '15d' } }),
        ]);
    });
    expect(result.current.preferences).toEqual({
        dashboard: { quality_period: '7d' },
        history: { period: '15d' },
    });
    expect(vi.mocked(axios.put).mock.calls.map(([, body]) => body)).toEqual([
        { dashboard: { quality_period: '7d' } },
        { history: { period: '15d' } },
    ]);
});
it('ignores a late read after changing accounts', async () => {
    let finish!: (value: { data: unknown }) => void;
    vi.mocked(axios.get)
        .mockImplementationOnce(
            () =>
                new Promise(resolve => {
                    finish = resolve;
                })
        )
        .mockResolvedValue({ data: { history: { period: '30d' } } });
    const { result, rerender } = renderHook(() => useUiPreferences());
    act(() => {
        auth.token += 'new';
        auth.user = { username: '5550102' };
        rerender();
    });
    await waitFor(() => expect(result.current.preferences.history?.period).toBe('30d'));
    await act(async () => finish({ data: { history: { period: '7d' } } }));
    expect(result.current.preferences.history?.period).toBe('30d');
});
it('reports failures without claiming that a choice was saved', async () => {
    vi.mocked(axios.put).mockRejectedValue(Error('private error'));
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
        expect(await result.current.save({ history: { period: '7d' } })).toBe(false);
    });
    expect(result.current.preferences.history).toBeUndefined();
    expect(result.current.error).toBe('Could not save display preferences. Try again.');
});
it('shares one account read across card consumers and serializes delayed writes', async () => {
    let finish!: (value: { data: unknown }) => void;
    vi.mocked(axios.put)
        .mockImplementationOnce(
            () =>
                new Promise(resolve => {
                    finish = resolve;
                })
        )
        .mockResolvedValue({ data: { dashboard: { quality_period: '30d' } } });
    const first = renderHook(() => useUiPreferences()),
        second = renderHook(() => useUiPreferences());
    await waitFor(() => expect(first.result.current.loading).toBe(false));
    expect(axios.get).toHaveBeenCalledTimes(1);
    let pending!: Promise<boolean[]>;
    act(() => {
        pending = Promise.all([
            first.result.current.save({ dashboard: { outcomes_period: '7d' } }),
            second.result.current.save({ dashboard: { quality_period: '30d' } }),
        ]);
    });
    await waitFor(() => expect(axios.put).toHaveBeenCalledTimes(1));
    await act(async () => {
        finish({ data: { dashboard: { outcomes_period: '7d' } } });
        await pending;
    });
    expect(axios.put).toHaveBeenCalledTimes(2);
    expect(first.result.current.preferences.dashboard).toEqual({
        outcomes_period: '7d',
        quality_period: '30d',
    });
    expect(second.result.current.preferences).toEqual(first.result.current.preferences);
});
it('never sends a queued mutation under a replacement identity', async () => {
    let finish!: (value: { data: unknown }) => void;
    vi.mocked(axios.put).mockImplementationOnce(
        () =>
            new Promise(resolve => {
                finish = resolve;
            })
    );
    const { result, rerender } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    let pending!: Promise<boolean[]>;
    act(() => {
        pending = Promise.all([
            result.current.save({ history: { period: '7d' } }),
            result.current.save({ dashboard: { quality_period: '30d' } }),
        ]);
    });
    await waitFor(() => expect(axios.put).toHaveBeenCalledTimes(1));
    act(() => {
        auth.token += 'replacement';
        auth.user = { username: '5550103' };
        rerender();
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
        finish({ data: { history: { period: '7d' } } });
        expect(await pending).toEqual([false, false]);
    });
    expect(axios.put).toHaveBeenCalledTimes(1);
    expect(result.current.preferences).toEqual({});
});
it('keeps an independent failed choice visible until retry confirms that patch', async () => {
    vi.mocked(axios.put)
        .mockRejectedValueOnce(Error('Synthetic failure'))
        .mockResolvedValueOnce({ data: { dashboard: { quality_period: '30d' } } })
        .mockResolvedValueOnce({
            data: { dashboard: { outcomes_period: '7d', quality_period: '30d' } },
        });
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
        await result.current.save({ dashboard: { outcomes_period: '7d' } });
        await result.current.save({ dashboard: { quality_period: '30d' } });
    });
    expect(result.current.error).toBe('Could not save display preferences. Try again.');
    expect(result.current.preferences.dashboard).toEqual({ quality_period: '30d' });
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.error).toBe(''));
    // The retry carries the confirmed sibling too, so the server's shallow merge keeps it.
    expect(vi.mocked(axios.put).mock.calls[2][1]).toEqual({ dashboard: { quality_period: '30d', outcomes_period: '7d' } });
    expect(result.current.preferences.dashboard).toEqual({
        outcomes_period: '7d',
        quality_period: '30d',
    });
});
it('requires the write response to confirm the selected values', async () => {
    vi.mocked(axios.put).mockResolvedValue({ data: {} });
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
        expect(await result.current.save({ history: { period: '7d' } })).toBe(false);
    });
    expect(result.current.preferences).toEqual({});
    expect(result.current.error).toBe('Could not save display preferences. Try again.');
});
it('does not retry an obsolete failed value over a newer queued choice', async () => {
    let fail!: (error: Error) => void;
    let finish!: (value: { data: unknown }) => void;
    vi.mocked(axios.put)
        .mockImplementationOnce(
            () =>
                new Promise((_resolve, reject) => {
                    fail = reject;
                })
        )
        .mockImplementationOnce(
            () =>
                new Promise(resolve => {
                    finish = resolve;
                })
        );
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    let pending!: Promise<boolean[]>;
    act(() => {
        pending = Promise.all([
            result.current.save({ history: { period: '7d' } }),
            result.current.save({ history: { period: '30d' } }),
        ]);
    });
    await waitFor(() => expect(axios.put).toHaveBeenCalledTimes(1));
    await act(async () => {
        fail(Error('Synthetic failure'));
    });
    await waitFor(() => expect(axios.put).toHaveBeenCalledTimes(2));
    // The newer explicit choice supersedes the old failed value while it saves.
    expect(result.current.error).toBe('');
    await act(async () => {
        finish({ data: { history: { period: '30d' } } });
        await pending;
    });
    expect(result.current.preferences.history?.period).toBe('30d');
});
it('drops server-owned notices on reads and never includes them in preference writes', async () => {
    const notices = { read: ['synthetic-notice'], dismissed: ['whats-new-8.0'] };
    vi.mocked(axios.get).mockResolvedValue({
        data: { dashboard: { outcomes_period: '24h' }, notices },
    });
    vi.mocked(axios.put).mockResolvedValue({
        data: { dashboard: { outcomes_period: '24h' }, history: { period: '7d' }, notices },
    });
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.preferences).toEqual({ dashboard: { outcomes_period: '24h' } });
    await act(async () => {
        expect(await result.current.save({ history: { period: '7d' } })).toBe(true);
    });
    expect(result.current.preferences).toEqual({
        dashboard: { outcomes_period: '24h' },
        history: { period: '7d' },
    });
    expect(vi.mocked(axios.put).mock.calls[0][1]).toEqual({ history: { period: '7d' } });
    const snapshot = {
        dashboard: { outcomes_period: '24h' as const },
        history: { period: '7d' as const },
        notices,
    };
    await act(async () => {
        expect(await result.current.save(snapshot)).toBe(true);
    });
    expect(vi.mocked(axios.put).mock.calls[1][1]).toEqual({
        dashboard: { outcomes_period: '24h' },
        history: { period: '7d' },
    });
});
it('sends each changed group whole so the server shallow merge keeps sibling card choices', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { dashboard: { calls_window: '1h' } } });
    vi.mocked(axios.put).mockImplementation(async (_url, body) => ({ data: body }));
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.preferences.dashboard?.calls_window).toBe('1h'));
    await act(async () => {
        await result.current.save({ dashboard: { outcomes_period: '7d' } });
    });
    expect(vi.mocked(axios.put).mock.calls[0][1]).toEqual({ dashboard: { calls_window: '1h', outcomes_period: '7d' } });
    expect(result.current.preferences.dashboard).toEqual({ calls_window: '1h', outcomes_period: '7d' });
});
it('rejects unknown period values and malformed period keys', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { periods: { 'agents.calls': '15d' } } });
    const { result } = renderHook(() => useUiPreferences());
    await waitFor(() => expect(result.current.error).not.toBe(''));
    expect(() => result.current.save({ periods: { 'Bad Key': '7d' } })).toThrow();
});
