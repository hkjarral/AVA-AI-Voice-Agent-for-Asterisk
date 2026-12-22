// @vitest-environment jsdom
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { streamDeliveryAge, ageLiveSnapshot, parseSseMessages, useLiveStatus, type LiveStatusSnapshot } from './useLiveStatus';

const auth = vi.hoisted(() => ({token: 'test-token' as string | null}));
vi.mock('../auth/AuthContext', () => ({useAuth: () => auth}));

const snapshot = (eventId: number, state = 'ready'): LiveStatusSnapshot => ({
  version: 1,
  event_id: eventId,
  generated_at: '2026-06-26T00:00:00Z',
  summary: { state, component_count: 1 },
  components: {
    ai_engine: {
      state,
      freshness: 'fresh',
      summary: 'AI Engine connected',
      source: 'probe',
      updated_at: '2026-06-26T00:00:00Z',
      details: {},
      metrics: {},
      warnings: [],
      errors: [],
    },
  },
});

describe('parseSseMessages', () => {
  it('parses complete messages and returns partial rest', () => {
    const parsed = parseSseMessages(
      'id: 7\nevent: snapshot\ndata: {"ok":true}\n\nid: 8\nevent: snapshot\n'
    );

    expect(parsed.messages).toEqual([
      { id: '7', event: 'snapshot', data: '{"ok":true}' },
    ]);
    expect(parsed.rest).toBe('id: 8\nevent: snapshot\n');
  });

  it('joins multi-line data fields', () => {
    const parsed = parseSseMessages('event: snapshot\ndata: {"a":1,\ndata: "b":2}\n\n');

    expect(parsed.messages[0].data).toBe('{"a":1,\n"b":2}');
  });
});

describe('useLiveStatus', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    auth.token = 'test-token';
  });

  it('ages a silent connected stream and stops presenting its observations as live', async () => {
    vi.useFakeTimers();
    const stream = new ReadableStream({ cancel() {} });
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(1)})
      .mockResolvedValueOnce({ok: true, body: stream}));
    const {result, unmount} = renderHook(() => useLiveStatus());
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(result.current.connected).toBe(true);
    expect(result.current.isStale).toBe(false);
    await act(async () => { await vi.advanceTimersByTimeAsync(16_000); });
    expect(result.current.isStale).toBe(true);
    expect(result.current.snapshot?.components.ai_engine.freshness).toBe('stale');
    expect(result.current.snapshot?.components.ai_engine.summary).toBe('AI Engine connected');
    unmount();
  });

  it('uses the server cadence before aging a healthy observation stale', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce({ok:true,json:async()=>({...snapshot(1),observation_cadence_seconds:15})})
      .mockResolvedValueOnce({ok:true,body:new ReadableStream({cancel(){}})}));
    const {result,unmount}=renderHook(()=>useLiveStatus());
    await act(()=>vi.advanceTimersByTimeAsync(16_000));
    expect(result.current.isStale).toBe(false);
    expect(result.current.snapshot?.components.ai_engine.freshness).toBe('fresh');
    await act(()=>vi.advanceTimersByTimeAsync(22_000));
    expect(result.current.isStale).toBe(true);
    expect(result.current.snapshot?.components.ai_engine.freshness).toBe('stale');
    unmount();
  });

  it('keeps the aged snapshot identity stable when neither data nor observation age changes', async () => {
    vi.stubGlobal('fetch',vi.fn()
      .mockResolvedValueOnce({ok:true,json:async()=>snapshot(1)})
      .mockResolvedValueOnce({ok:true,body:new ReadableStream({cancel(){}})}));
    const {result,rerender,unmount}=renderHook(()=>useLiveStatus());
    await waitFor(()=>expect(result.current.snapshot?.event_id).toBe(1));
    const first=result.current.snapshot;
    rerender();
    expect(result.current.snapshot).toBe(first);
    unmount();
  });

  it('pauses the age clock and silent reconnect while hidden, then ages immediately on return', async () => {
    vi.useFakeTimers();
    let hidden=false;
    vi.spyOn(document,'hidden','get').mockImplementation(()=>hidden);
    const cancel=vi.fn();
    const fetchMock=vi.fn()
      .mockResolvedValueOnce({ok:true,json:async()=>snapshot(1)})
      .mockResolvedValueOnce({ok:true,body:new ReadableStream({cancel})});
    vi.stubGlobal('fetch',fetchMock);
    const {result,unmount}=renderHook(()=>useLiveStatus());
    await act(()=>vi.advanceTimersByTimeAsync(1));
    const first=result.current.snapshot;
    hidden=true;
    act(()=>document.dispatchEvent(new Event('visibilitychange')));
    await act(()=>vi.advanceTimersByTimeAsync(60_000));
    expect(result.current.snapshot).toBe(first);
    expect(cancel).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    hidden=false;
    await act(async()=>document.dispatchEvent(new Event('visibilitychange')));
    expect(result.current.isStale).toBe(true);
    expect(cancel).toHaveBeenCalledTimes(1);
    unmount();
  });

  it('pauses fallback polling in a hidden tab and resumes one read on return', async () => {
    vi.useFakeTimers();
    let hidden=false;
    vi.spyOn(document,'hidden','get').mockImplementation(()=>hidden);
    const fetchMock=vi.fn()
      .mockResolvedValueOnce({ok:true,json:async()=>snapshot(1)})
      .mockResolvedValueOnce({ok:false,status:503})
      .mockResolvedValueOnce({ok:true,json:async()=>snapshot(2)})
      .mockResolvedValueOnce({ok:true,body:new ReadableStream({cancel(){}})});
    vi.stubGlobal('fetch',fetchMock);
    const {result,unmount}=renderHook(()=>useLiveStatus());
    await act(()=>vi.advanceTimersByTimeAsync(1));
    hidden=true;
    act(()=>document.dispatchEvent(new Event('visibilitychange')));
    await act(()=>vi.advanceTimersByTimeAsync(20_000));
    expect(fetchMock).toHaveBeenCalledTimes(2);
    hidden=false;
    await act(async()=>document.dispatchEvent(new Event('visibilitychange')));
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(result.current.snapshot?.event_id).toBe(2);
    unmount();
  });

  it('bounds an unresponsive initial read and exposes a retrying unavailable state', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})));
    const {result, unmount} = renderHook(() => useLiveStatus());
    await act(async () => { await vi.advanceTimersByTimeAsync(10_001); });
    expect(result.current.loading).toBe(false);
    expect(result.current.isStale).toBe(true);
    expect(result.current.error).toContain('timed out');
    unmount();
  });

  it('falls back to polling when opening the event stream hangs', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(1)})
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(2)})
      .mockResolvedValue({ok: false, status: 503});
    vi.stubGlobal('fetch', fetchMock);
    const {result, unmount} = renderHook(() => useLiveStatus());
    await act(async () => { await vi.advanceTimersByTimeAsync(15_001); });
    expect(result.current.snapshot?.event_id).toBe(2);
    expect(result.current.isStale).toBe(false);
    unmount();
  });

  it('removes the previous account snapshot immediately on logout', async () => {
    const stream = new ReadableStream({cancel() {}});
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(1)})
      .mockResolvedValueOnce({ok: true, body: stream});
    vi.stubGlobal('fetch', fetchMock);
    const {result, rerender, unmount} = renderHook(() => useLiveStatus());
    await waitFor(() => expect(result.current.snapshot?.event_id).toBe(1));
    auth.token = null;
    rerender();
    expect(result.current.snapshot).toBeNull();
    expect(result.current.isStale).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    unmount();
  });

  it('treats malformed component entries as an unavailable observation', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ok: true, json: async () => ({...snapshot(1),components:{sessions:null}})}));
    const {result, unmount} = renderHook(() => useLiveStatus());
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.snapshot).toBeNull();
    expect(result.current.isStale).toBe(true);
    expect(result.current.error).toContain('Invalid');
    unmount();
  });

  it('retains but marks the last observation stale when an SSE snapshot is invalid JSON', async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream({start(controller) {
      controller.enqueue(encoder.encode('event: snapshot\ndata: {broken JSON}\n\n'));
    }});
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce({ok:true, json:async () => snapshot(1)})
      .mockResolvedValueOnce({ok:true, body:stream}));
    const {result, unmount} = renderHook(() => useLiveStatus());
    await waitFor(() => expect(result.current.mode).toBe('poll'));
    expect(result.current.snapshot?.event_id).toBe(1);
    expect(result.current.isStale).toBe(true);
    expect(result.current.connected).toBe(false);
    unmount();
  });

  it('returns to polling immediately when a reconnected stream closes', async () => {
    vi.useFakeTimers();
    let connection!: ReadableStreamDefaultController<Uint8Array>;
    const stream = new ReadableStream<Uint8Array>({start(controller) { connection = controller; }});
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(1)})
      .mockResolvedValueOnce({ok: false, status: 503})
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(2)})
      .mockResolvedValueOnce({ok: true, body: stream});
    vi.stubGlobal('fetch', fetchMock);
    const {result, unmount} = renderHook(() => useLiveStatus());
    await act(async () => { await vi.advanceTimersByTimeAsync(5_001); });
    expect(result.current.connected).toBe(true);
    await act(async () => { connection.close(); });
    expect(result.current.connected).toBe(false);
    expect(result.current.mode).toBe('poll');
    expect(result.current.snapshot?.event_id).toBe(2);
    expect(result.current.isStale).toBe(false);
    unmount();
  });

  it('reconnects a silent stream after expiry and cleans up all retry work on unmount', async () => {
    vi.useFakeTimers();
    const cancel = vi.fn();
    const firstStream = new ReadableStream({cancel});
    const secondCancel = vi.fn();
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(1)})
      .mockResolvedValueOnce({ok: true, body: firstStream})
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(2)})
      .mockResolvedValueOnce({ok: true, body: new ReadableStream({cancel: secondCancel})});
    vi.stubGlobal('fetch', fetchMock);
    const {result, unmount} = renderHook(() => useLiveStatus());
    await act(async () => { await vi.advanceTimersByTimeAsync(45_001); });
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(result.current.snapshot?.components.ai_engine.freshness).toBe('expired');
    expect(result.current.isStale).toBe(true);
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(result.current.snapshot?.event_id).toBe(2);
    expect(result.current.connected).toBe(true);
    unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(secondCancel).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('ignores a late previous-account response after a token change', async () => {
    let resolveOld!: (response: unknown) => void;
    const fetchMock = vi.fn()
      .mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
      .mockResolvedValueOnce({ok: true, json: async () => snapshot(2)})
      .mockResolvedValueOnce({ok: true, body: new ReadableStream({cancel() {}})});
    vi.stubGlobal('fetch', fetchMock);
    const {result, rerender, unmount} = renderHook(() => useLiveStatus());
    auth.token = 'other-token';
    rerender();
    expect(result.current.snapshot).toBeNull();
    await waitFor(() => expect(result.current.snapshot?.event_id).toBe(2));
    await act(async () => { resolveOld({ok: true, json: async () => snapshot(1)}); });
    expect(result.current.snapshot?.event_id).toBe(2);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[1][1].headers).toEqual({Authorization: 'Bearer other-token'});
    unmount();
  });

  it('fetches the initial snapshot with the bearer token', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => snapshot(1),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
      });
    vi.stubGlobal('fetch', fetchMock);

    const { result, unmount } = renderHook(() => useLiveStatus());

    await waitFor(() => expect(result.current.snapshot?.event_id).toBe(1));
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/system/live-status',
      expect.objectContaining({
        headers: { Authorization: 'Bearer test-token' },
      }),
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/system/live-status/stream',
      expect.objectContaining({
        headers: { Authorization: 'Bearer test-token' },
      }),
    );
    expect(result.current.mode).toBe('poll');
    expect(result.current.connected).toBe(false);
    expect(result.current.isStale).toBe(false); // A fresh HTTP observation survives an SSE-only failure.

    unmount();
  });

  it('applies snapshots received from the SSE stream', async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(
          `id: 2\nevent: snapshot\ndata: ${JSON.stringify(snapshot(2, 'degraded'))}\n\n`
        ));
      },
      cancel() {},
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => snapshot(1),
      })
      .mockResolvedValueOnce({
        ok: true,
        body: stream,
      });
    vi.stubGlobal('fetch', fetchMock);

    const { result, unmount } = renderHook(() => useLiveStatus());

    await waitFor(() => expect(result.current.snapshot?.event_id).toBe(2));
    expect(result.current.snapshot?.summary.state).toBe('degraded');
    expect(result.current.connected).toBe(true);
    expect(result.current.mode).toBe('stream');

    unmount();
  });

  it('retries the SSE stream after falling back to polling', async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream({
      start(controller) {
        controller.enqueue(encoder.encode(
          `id: 3\nevent: snapshot\ndata: ${JSON.stringify(snapshot(3, 'ready'))}\n\n`
        ));
      },
      cancel() {},
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => snapshot(1),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 503,
      })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => snapshot(2, 'degraded'),
      })
      .mockResolvedValueOnce({
        ok: true,
        body: stream,
      });
    vi.stubGlobal('fetch', fetchMock);

    const { result, unmount } = renderHook(() => useLiveStatus(10));

    await waitFor(() => expect(result.current.snapshot?.event_id).toBe(3));
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/system/live-status',
      '/api/system/live-status/stream',
      '/api/system/live-status',
      '/api/system/live-status/stream',
    ]);
    expect(result.current.connected).toBe(true);
    expect(result.current.mode).toBe('stream');

    unmount();
  });
});

it('ages usage proof in both component aliases without changing unrelated observation age', () => {
  const value = snapshot(1);
  value.components.local_ai_server = {...value.components.ai_engine, details: {pipeline_llm: {builtin_llm_needed: false, usage_valid_for_ms: 1000}}};
  const delayed = ageLiveSnapshot(value, 0, 500);
  expect(delayed.components.local_ai_server.details.pipeline_llm.usage_valid_for_ms).toBe(500);
  expect(delayed.components.ai_engine.freshness).toBe(value.components.ai_engine.freshness);
  const expired = ageLiveSnapshot(delayed, 500);
  expect(expired.local_ai_server?.details.pipeline_llm.usage_valid_for_ms).toBe(0);
  expect(value.components.local_ai_server.details.pipeline_llm.usage_valid_for_ms).toBe(1000);
});

it('rejects a delayed older SSE frame and accepts a new backend epoch', async () => {
  const encoder=new TextEncoder();
  let writer!:ReadableStreamDefaultController<Uint8Array>;
  const stream=new ReadableStream<Uint8Array>({start(controller){writer=controller;}});
  const current={...snapshot(100),generated_at:'2026-12-21T10:00:02Z'};
  vi.stubGlobal('fetch',vi.fn().mockResolvedValueOnce({ok:true,json:async()=>current}).mockResolvedValueOnce({ok:true,body:stream}));
  const view=renderHook(()=>useLiveStatus());
  try {
    await waitFor(()=>expect(view.result.current.connected).toBe(true));
    await act(async()=>{writer.enqueue(encoder.encode(`event: snapshot\ndata: ${JSON.stringify({...snapshot(200),generated_at:'2026-12-21T10:00:01Z'})}\n\n`));});
    expect(view.result.current.snapshot?.event_id).toBe(100);
    await act(async()=>{writer.enqueue(encoder.encode(`event: snapshot\ndata: ${JSON.stringify({...snapshot(0),generated_at:'2026-12-21T10:00:03Z'})}\n\n`));});
    await waitFor(()=>expect(view.result.current.snapshot?.event_id).toBe(0));
  } finally {view.unmount();}
});

it('deducts stream delay from usage evidence without comparing browser and server time', () => {
    const http = {...snapshot(1), generated_at: '2026-12-21T10:00:00Z'};
    const frame = {...snapshot(2), generated_at: '2026-12-21T10:00:03Z'};
    frame.components.local_ai_server = {...frame.components.ai_engine, details: {pipeline_llm: {usage_valid_for_ms: 1000}}};
    const age = streamDeliveryAge(http, frame, 5000);
    expect(age).toBe(2000);
    expect(ageLiveSnapshot(frame, 0, age).components.local_ai_server.details.pipeline_llm.usage_valid_for_ms).toBe(0);
    expect(streamDeliveryAge(http, frame, 3500)).toBe(500);
    expect(streamDeliveryAge(http, {...frame, generated_at: ''}, 3500)).toBe(Infinity);
});


it('ages delayed frames by server monotonic time across wall clock adjustments', () => {
  const reference = {clock_id: 'same', generated_monotonic_ms: 1000, generated_at: '2026-12-01T00:00:00Z'} as LiveStatusSnapshot;
  const frame = {...reference, generated_monotonic_ms: 4000, generated_at: '2026-12-01T03:00:00Z'};
  expect(streamDeliveryAge(reference, frame, 5000)).toBe(2000);
  expect(streamDeliveryAge(reference, {...frame, clock_id: 'restart'}, 5000)).toBe(Infinity);
});

describe('hub handoff recovery', () => {
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });
  const hubSnapshot = (hub: string, id: number) => ({
    ...snapshot(id), clock_id: hub, generated_monotonic_ms: 1000,
    components: {...snapshot(id).components, local_ai_server: {
      ...snapshot(id).components.ai_engine,
      details: {pipeline_llm: {usage_valid_for_ms: 10000}},
    }},
  });
  const frameStream = (value: LiveStatusSnapshot, cancel = vi.fn()) => new ReadableStream<Uint8Array>({
    start(controller) { controller.enqueue(new TextEncoder().encode(`event: snapshot\ndata: ${JSON.stringify(value)}\n\n`)); },
    cancel,
  });

  it('expires old proof, waits for retry, then accepts the new HTTP hub even with lower event IDs', async () => {
    vi.useFakeTimers();
    const cancel = vi.fn();
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ok: true, json: async () => hubSnapshot('A', 50)})
      .mockResolvedValueOnce({ok: true, body: frameStream(hubSnapshot('B', 1), cancel)})
      .mockResolvedValueOnce({ok: true, json: async () => hubSnapshot('B', 1)})
      .mockResolvedValueOnce({ok: true, body: frameStream(hubSnapshot('B', 2))});
    vi.stubGlobal('fetch', fetchMock);
    const {result, unmount} = renderHook(() => useLiveStatus(1000));
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(result.current.connected).toBe(false);
    expect(result.current.snapshot?.components.local_ai_server.details.pipeline_llm.usage_valid_for_ms).toBe(0);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(result.current.snapshot?.clock_id).toBe('B');
    expect(result.current.snapshot?.event_id).toBe(2);
    expect(result.current.snapshot?.components.local_ai_server.details.pipeline_llm.usage_valid_for_ms).toBeGreaterThan(0);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('bounds repeated multi-worker mismatches and cancels retries on unmount', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn().mockImplementation(async (url: string) => url.endsWith('/stream')
      ? {ok: true, body: frameStream(hubSnapshot('B', 1))}
      : {ok: true, json: async () => hubSnapshot('A', 50)});
    vi.stubGlobal('fetch', fetchMock);
    const {result, unmount} = renderHook(() => useLiveStatus(0));
    await act(async () => { await vi.advanceTimersByTimeAsync(999); });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(result.current.connected).toBe(false);
    await act(async () => { await vi.advanceTimersByTimeAsync(2001); });
    expect(fetchMock.mock.calls.length).toBeLessThanOrEqual(8);
    unmount();
    const count = fetchMock.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(fetchMock).toHaveBeenCalledTimes(count);
    expect(vi.getTimerCount()).toBe(0);
  });
});
