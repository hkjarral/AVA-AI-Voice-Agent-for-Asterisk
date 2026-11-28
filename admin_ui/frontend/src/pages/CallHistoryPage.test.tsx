// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import { toast } from 'sonner';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';

import AskAvaDrawer from '../components/assistant/AskAvaDrawer';
import CallHistoryPage from './CallHistoryPage';

const mocks = vi.hoisted(() => ({ confirm: vi.fn(), admin:true, content:false, recovery:false }));
vi.mock('../auth/AuthContext', () => ({useAuth:()=>({user:{username:"operator",is_recovery:mocks.recovery},isAdmin:mocks.admin,capabilities:mocks.admin ? ['calls.read','config.read','calls.content'] : ['calls.read','config.read', ...(mocks.content ? ['calls.content'] : [])]})}));

vi.mock('axios');
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));
vi.mock('../hooks/useConfirmDialog', () => ({
    useConfirmDialog: () => ({ confirm: mocks.confirm }),
}));

const callDetail = {
    id: 'record-1',
    call_id: 'asterisk-1',
    caller_number: '13164619284',
    caller_name: 'Alice',
    called_number: null,
    start_time: '2026-07-19T21:16:10+00:00',
    end_time: '2026-07-19T21:17:29+00:00',
    duration_seconds: 79,
    provider_name: 'deepgram',
    pipeline_name: null,
    pipeline_components: {},
    context_name: 'demo_deepgram',
    routing_method: 'ai_agent',
    voice: null,
    voice_source: null,
    outcome: 'completed',
    error_message: null,
    avg_turn_latency_ms: 600,
    max_turn_latency_ms: 750,
    total_turns: 2,
    barge_in_count: 0,
    caller_audio_format: 'ulaw',
    codec_alignment_ok: true,
    conversation_history: [],
    transfer_destination: null,
    tool_calls: [],
    pre_call_tool_calls: [],
    post_call_tool_calls: [],
    external_platform: 'vicidial',
    external_call_id: 'V7191416030000000039',
    external_direction: 'outbound',
    external_disposition: 'AIHU',
    external_metadata: {
        mapping_name: 'AVA Lab Remote Agent',
        finalized: true,
        session: { agent_user: '9001' },
        events: [],
    },
    call_metadata: { customer_tier: 'gold' },
    call_metadata_updates: [
        {
            field: 'customer_tier',
            source: 'agent_correction',
            updated_at: '2026-07-19T21:16:45+00:00',
        },
    ],
};

const LocationProbe = () => {
    const location = useLocation();
    return <div data-testid="location-search">{location.search}</div>;
};

const FullLocationProbe = () => {
    const location = useLocation();
    return <div data-testid="full-location">{`${location.pathname}${location.search}${location.hash}`}</div>;
};

describe('CallHistoryPage deep links', () => {
    it('applies Dashboard failure and UTC-window filters to both list and statistics',async()=>{
        const since='2026-01-01T10:30:00+00:00', until='2026-01-02T10:30:00+00:00';
        const params=new URLSearchParams({outcome:'failed,error,abandoned',start_date:since,end_date:until});
        render(<MemoryRouter initialEntries={['/history?'+params]}><CallHistoryPage/></MemoryRouter>);
        await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/calls',expect.objectContaining({params:expect.objectContaining({outcome:'failed,error,abandoned',start_date:since,end_date:until})})));
        await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/calls/stats',expect.objectContaining({params:expect.objectContaining({outcome:'failed,error,abandoned',start_date:since,end_date:until})})));
    });

    beforeEach(() => {
        vi.clearAllMocks();
        mocks.admin = true;
        mocks.content = false;
        mocks.recovery = false;
        mocks.confirm.mockResolvedValue(false);
        vi.mocked(axios.get).mockImplementation(async url => {
            if (url === '/api/calls') {
                return { data: { calls: [callDetail], total: 51, total_pages: 2 } };
            }
            if (url === '/api/calls/stats') return { data: null };
            if (url === '/api/calls/redaction-policy') {
                return {
                    data: {
                        configured_mode: 'show_routing',
                        configured_value_valid: true,
                        pending_restart: true,
                        modes: {
                            strict: 'Redact credentials, caller data, free text, and routing details.',
                            show_routing: 'Show destinations and extensions while redacting credentials and caller data.',
                            off: 'Persist in-call tool diagnostics verbatim.',
                        },
                    },
                };
            }
            if (url === '/api/calls/filters') {
                return { data: { providers: [], pipelines: [], contexts: [], outcomes: [] } };
            }
            if (url === '/api/calls/asterisk-1/compare') return { data: {
                other_call_id: 'earlier', basis: 'legacy record',
                differences: [{ field: 'providers.demo.api_key', other: 'changed', this: 'changed' }],
                revisions_between: [{ rev: 4, ts: '2026-07-19T20:00:00Z', summary: 'Provider setting updated' }],
            } };
            if (url === '/api/calls/asterisk-1/stages') {
                const names = ['reached', 'greeting', 'caller_audio', 'speech_recognised', 'reply_generated',
                    'reply_spoken', 'tools', 'transfer', 'hangup'];
                return { data: {
                    stages: names.map((name, i) => ({ name, status: i === 1 ? 'failed' : 'unknown',
                        detail: i === 1 ? 'provider setup: authentication' : 'no recorded observation',
                        source: i === 1 ? 'provider' : null, at_ms: i === 1 ? 0 : null })),
                    explain: { failing_stage: 'greeting', legacy: false, not_observed: ['caller_audio'],
                        evidence: ['provider rejected authentication'], next_step: 'Verify the configured provider key.' },
                }};
            }
            if (url === '/api/agents') return { data: [] };
            if (url === '/api/calls/record-1') return { data: callDetail };
            if (url === '/api/calls/record-1/notes') return {data:{notes:[]}};
            if (url === '/api/calls/record-1/recording') {
                return {
                    data: {
                        has_recording: false,
                        filename: null,
                        file_path: null,
                        file_size_bytes: 0,
                        duration_hint: null,
                    },
                };
            }
            throw new Error(`Unexpected GET ${url}`);
        });
    });

    it.each([['/history', true], ['/history?id=record-1', false]] as const)(
        'opens operator notes at the normal call detail entry %s', async (url, clickRow) => {
            mocks.admin = clickRow;
            mocks.content = true;
            render(<MemoryRouter initialEntries={[url]}><CallHistoryPage /></MemoryRouter>);
            if (clickRow) fireEvent.click(await screen.findByText('Alice'));
            expect(await screen.findByRole('heading', { name: 'Call notes' })).toBeVisible();
            expect(await screen.findByText('No notes on this call yet.')).toBeVisible();
        }
    );

    it.each([[true, true], [false, false]])(
        'does not load call notes without a named content session (admin %s, recovery %s)', async (admin, recovery) => {
            mocks.admin = admin;
            mocks.recovery = recovery;
            render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /></MemoryRouter>);
            expect(await screen.findByRole('heading', {name:'What happened'})).toBeVisible();
            expect(screen.queryByRole('heading', {name:'Call notes'})).toBeNull();
            expect(vi.mocked(axios.get).mock.calls.some(([path]) => path.endsWith('/notes'))).toBe(false);
        }
    );

    it('identifies a system phone call in the history row and its details', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        const phone = { ...callDetail, context_name: null, routing_method: 'system_phone', provider_name: 'call_ava' };
        vi.mocked(axios.get).mockImplementation(async (url, options) => {
            if (url === '/api/calls') return {data: {calls: [phone], total: 1, total_pages: 1}};
            if (url === '/api/calls/record-1') return {data: phone};
            return originalGet(url, options);
        });
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByRole('heading', {name: 'What happened'})).toBeVisible();
        expect(screen.getAllByText('Call AVA · System call')).toHaveLength(2);
        expect(screen.queryByRole('heading', {name:'Call notes'})).toBeNull();
        expect(vi.mocked(axios.get).mock.calls.some(([path]) => path.endsWith('/notes'))).toBe(false);
        expect(screen.queryByText('system_phone')).toBeNull();
    });

    it.each([false,true])('explains a masked call as a viewer and retains recorded stages on error (%s)', async fails => {
        mocks.admin = false;
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url,options) => {
            if (url === '/api/calls/record-1') return {data:{...callDetail,caller_number:'••••9284',caller_name:null,conversation_history:undefined}};
            return get(url,options);
        });
        if (fails) vi.mocked(axios.post).mockRejectedValue(new Error('private failure detail'));
        else vi.mocked(axios.post).mockResolvedValue({data:{text:'Call from ••••9284 ended.',evidence:['Greeting finished'],not_observed:['Caller speech'],model:null,disclosure:'No model was used.'}});
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /><AskAvaDrawer /></MemoryRouter>);
        const button = await screen.findByRole('button',{name:'Explain this call'});
        expect(screen.queryByRole('button',{name:'Delete this call'})).toBeNull();
        expect(screen.queryByLabelText('Search transcripts')).toBeNull();
        fireEvent.click(button);
        expect(axios.post).toHaveBeenCalledWith('/api/assistant/ask',{question:'Explain this call',call_id:'asterisk-1'},expect.objectContaining({signal:expect.any(AbortSignal)}));
        if (fails) {
            expect(await screen.findByText('Could not get an answer. Try again.')).toBeVisible();
            expect(screen.queryByText('private failure detail')).toBeNull();
        } else {
            for (const label of ['Call from ••••9284 ended.', 'Greeting finished', 'What could not be observed', 'Caller speech', 'No model was used.'])
                expect(await screen.findByText(label)).toBeVisible();
        }
        expect(await screen.findByRole('heading',{name:'What happened'})).toBeInTheDocument();
        expect(vi.mocked(axios.get).mock.calls.some(([url])=>url.endsWith('/recording'))).toBe(false);
    });

    it('loads only scoped logs on demand for a viewer with call content access', async () => {
        mocks.admin = false;
        mocks.content = true;
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url,options) => url === '/api/support/call-logs'
            ? {data:{found:true,available:true,events:[{ts:'12:00',level:'info',category:'engine',message:'Greeting played'}]}}
            : get(url,options));
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage/></MemoryRouter>);
        const open = await screen.findByRole('button',{name:'View call logs'});
        expect(screen.queryByText('Troubleshoot')).toBeNull();
        expect(vi.mocked(axios.get).mock.calls.some(([url])=>url === '/api/support/call-logs')).toBe(false);
        fireEvent.click(open);
        expect(await screen.findByText('Greeting played')).toBeVisible();
        expect(axios.get).toHaveBeenCalledWith('/api/support/call-logs', expect.objectContaining({params:{call_id:'asterisk-1',limit:50}}));
    });

    it('shows nine observed stages and explains the failure on the call detail', async () => {
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByRole('heading', { name: 'What happened' })).toBeVisible();
        expect(await screen.findAllByText('Not enough information')).toHaveLength(8);
        expect(screen.getByText('0 ms')).toBeVisible();
        fireEvent.click(screen.getByText('Recorded explanation'));
        expect(screen.getByText('provider rejected authentication')).toBeVisible();
        expect(screen.getByText('Verify the configured provider key.')).toBeVisible();
    });

    it('shows a limited legacy report and the reason registration is uncertain', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url !== '/api/calls/asterisk-1/stages') return originalGet(url, config);
            return { data: { stages: [
                { name: 'reached', status: 'unknown', source: null, at_ms: null, detail: 'recorded before the call was fully set up' },
                { name: 'greeting', status: 'unknown', source: null, at_ms: null, detail: 'no recorded observation' },
            ], explain: { legacy: true, evidence: [], not_observed: ['reached', 'greeting'], next_step: 'Check the dialplan.', failing_stage: null } } };
        });
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByText('Recorded before 8.0: limited detail')).toBeVisible();
        expect(screen.getByText('recorded before the call was fully set up')).toBeVisible();
        expect(screen.getAllByText('Not enough information')).toHaveLength(1);
    });

    it('labels the basis for a successful comparison and links its revisions', async () => {
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByRole('heading', { name: 'Compared with the last good call' })).toBeVisible();
        expect(await screen.findByText(/legacy record/)).toBeVisible();
        expect(screen.getByText('Changed between calls')).toBeVisible();
        expect(screen.getByRole('link', { name: /Provider setting updated/ })).toHaveAttribute('href', '/changes?rev=4');
    });

    it('shows an explicit empty comparison when no earlier successful call qualifies', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url !== '/api/calls/asterisk-1/compare') return originalGet(url, config);
            return { data: { other_call_id: null, basis: null, differences: [], revisions_between: [] } };
        });
        render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByText('No earlier successful call to compare with')).toBeVisible();
    });

    it('removes the deep-link id when closing so the modal stays closed', async () => {
        render(
            <MemoryRouter initialEntries={['/history?range=7d&id=record-1']}>
                <Routes>
                    <Route
                        path="/history"
                        element={
                            <>
                                <CallHistoryPage />
                                <LocationProbe />
                            </>
                        }
                    />
                </Routes>
            </MemoryRouter>
        );

        expect(await screen.findByRole('dialog', { name: 'Call Details' })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Close call details' }));

        await waitFor(() =>
            expect(screen.queryByRole('dialog', { name: 'Call Details' })).not.toBeInTheDocument()
        );
        expect(screen.getByTestId('location-search')).toHaveTextContent('?range=7d');
        expect(screen.getByTestId('location-search')).not.toHaveTextContent('id=record-1');
        expect(
            vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/calls/record-1')
        ).toHaveLength(1);
    });

    it('moves and traps focus, closes on Escape, and restores the previous focus', async () => {
        render(
            <MemoryRouter initialEntries={['/history?range=7d&id=record-1']}>
                <button type="button">Return target</button>
                <Routes>
                    <Route path="/history" element={<CallHistoryPage />} />
                </Routes>
            </MemoryRouter>
        );

        const returnTarget = screen.getByRole('button', { name: 'Return target' });
        returnTarget.focus();

        const dialog = await screen.findByRole('dialog', { name: 'Call Details' });
        await waitFor(() => expect(dialog).toHaveFocus());

        await screen.findByRole('link', { name: /Provider setting updated/ });
        await screen.findByLabelText('New note');
        const controls = dialog.querySelectorAll<HTMLElement>(
            'button:not([disabled]), a[href], summary, input:not([disabled]), textarea:not([disabled]), select:not([disabled])'
        );
        const firstButton = controls[0];
        const lastButton = controls[controls.length - 1];

        lastButton.focus();
        fireEvent.keyDown(document, { key: 'Tab' });
        expect(firstButton).toHaveFocus();

        firstButton.focus();
        fireEvent.keyDown(document, { key: 'Tab', shiftKey: true });
        expect(lastButton).toHaveFocus();

        fireEvent.keyDown(document, { key: 'Escape' });
        await waitFor(() => expect(dialog).not.toBeInTheDocument());
        expect(returnTarget).toHaveFocus();
    });

    it('surfaces the configured policy and links to its Environment setting', async () => {
        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
                <FullLocationProbe />
            </MemoryRouter>
        );

        expect(await screen.findByText('Tool history privacy: Show routing')).toBeInTheDocument();
        expect(screen.getByText('AI Engine restart pending')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Configure redaction' }));

        expect(screen.getByTestId('full-location')).toHaveTextContent(
            '/env?section=call-history#system'
        );
    });

    it('opens the dedicated call troubleshooting route without pinning an exact time range', async () => {
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <Routes>
                    <Route path="/history" element={<CallHistoryPage />} />
                    <Route path="/logs" element={<FullLocationProbe />} />
                </Routes>
            </MemoryRouter>
        );

        await screen.findByRole('dialog', { name: 'Call Details' });
        fireEvent.click(screen.getAllByRole('button', { name: 'Troubleshoot' })[0]);

        const location = await screen.findByTestId('full-location');
        expect(location).toHaveTextContent('/logs?');
        expect(location).toHaveTextContent('mode=troubleshoot');
        expect(location).toHaveTextContent('call_id=asterisk-1');
        expect(location).not.toHaveTextContent('since=');
        expect(location).not.toHaveTextContent('until=');
    });

    it('shows final metadata provenance and applies an exact-match filter', async () => {
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );

        expect(await screen.findByText('Call Metadata')).toBeInTheDocument();
        expect(screen.getByText('customer_tier')).toBeInTheDocument();
        expect(screen.getByText('gold')).toBeInTheDocument();
        expect(screen.getByText('Updated during call')).toBeInTheDocument();

        fireEvent.click(screen.getByTitle('Filters'));
        fireEvent.change(screen.getByLabelText('Metadata Field'), {
            target: { value: 'customer_tier' },
        });
        fireEvent.change(screen.getByLabelText('Metadata Value (exact)'), {
            target: { value: 'gold' },
        });

        await waitFor(() => {
            const callsRequest = vi.mocked(axios.get).mock.calls
                .filter(([url]) => url === '/api/calls')
                .slice(-1)[0];
            expect(callsRequest?.[1]).toMatchObject({
                params: {
                    call_metadata_key: 'customer_tier',
                    call_metadata_value: 'gold',
                },
            });
        });
    });

    it('resets to the first page when a metadata filter changes', async () => {
        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );

        expect(await screen.findByRole('button', { name: 'Previous page' })).toBeDisabled();
        const nextPage = screen.getByRole('button', { name: 'Next page' });
        expect(nextPage).toBeEnabled();
        fireEvent.click(nextPage);
        expect(await screen.findByText('Page 2 of 2')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Previous page' })).toBeEnabled();

        fireEvent.click(screen.getByRole('button', { name: 'Filters' }));
        fireEvent.change(screen.getByLabelText('Metadata Field'), {
            target: { value: 'customer_tier' },
        });

        expect(await screen.findByText('Page 1 of 2')).toBeInTheDocument();
        await waitFor(() => {
            const callsRequest = vi.mocked(axios.get).mock.calls
                .filter(([url]) => url === '/api/calls')
                .slice(-1)[0];
            expect(callsRequest?.[1]).toMatchObject({ params: { page: 1 } });
        });
    });

    it('hides selected outcomes in the list, the stats and the exports', async () => {
        const defaultGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/filters') {
                return { data: { providers: [], pipelines: [], contexts: [], outcomes: ['completed', 'abandoned'] } };
            }
            if (typeof url === 'string' && url.startsWith('/api/calls/export/')) return { data: new Blob() };
            return defaultGet(url, config);
        });
        window.URL.createObjectURL = vi.fn(() => 'blob:test');
        window.URL.revokeObjectURL = vi.fn();
        const downloadClick = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );

        fireEvent.click(await screen.findByTitle('Filters'));
        fireEvent.click(screen.getByRole('button', { name: 'Hide' }));
        fireEvent.click(await screen.findByLabelText('abandoned'));

        const lastParams = (url: string) => vi.mocked(axios.get).mock.calls
            .filter(([u]) => u === url)
            .slice(-1)[0]?.[1]?.params;
        await waitFor(() => {
            expect(lastParams('/api/calls')).toMatchObject({ exclude_outcome: 'abandoned', page: 1 });
            expect(lastParams('/api/calls/stats')).toEqual({ exclude_outcome: 'abandoned' });
        });
        expect(lastParams('/api/calls')).not.toHaveProperty('outcome');

        fireEvent.click(screen.getByRole('button', { name: /CSV/ }));
        await waitFor(() => {
            expect(lastParams('/api/calls/export/csv')).toEqual({ exclude_outcome: 'abandoned' });
        });
        downloadClick.mockRestore();

        fireEvent.click(screen.getByText('Clear all'));
        await waitFor(() => {
            expect(lastParams('/api/calls/stats')).toEqual({});
        });
    });

    it('keeps the latest calls and pagination when an older request resolves last', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        const pending = new Map<string, (value: unknown) => void>();
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls') {
                const caller = (config?.params as Record<string, string> | undefined)?.caller_name;
                if (caller) return new Promise(resolve => pending.set(caller, resolve));
            }
            return get(url, config);
        });

        render(<MemoryRouter initialEntries={['/history']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByText('Alice')).toBeInTheDocument();
        fireEvent.click(screen.getByTitle('Filters'));
        const callerName = screen.getByPlaceholderText('Name');
        fireEvent.change(callerName, { target: { value: 'Alice' } });
        await waitFor(() => expect(pending.has('Alice')).toBe(true));
        fireEvent.change(callerName, { target: { value: 'Bob' } });
        await waitFor(() => expect(pending.has('Bob')).toBe(true));

        await act(async () => { pending.get('Bob')!({ data: {
            calls: [{ ...callDetail, id: 'record-bob', caller_name: 'Bob' }], total: 1, total_pages: 1,
        } }); });
        expect(await screen.findByText('Bob')).toBeInTheDocument();
        await act(async () => { pending.get('Alice')!({ data: { calls: [callDetail], total: 51, total_pages: 3 } }); });

        expect(screen.getByText('Bob')).toBeInTheDocument();
        expect(screen.queryByText('Alice')).not.toBeInTheDocument();
        expect(screen.getByText('Page 1 of 1')).toBeInTheDocument();
        expect(screen.getByText('Showing 1 to 1 of 1 calls')).toBeInTheDocument();
    });

    it('ignores an older list failure while the current request is still loading', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        const pending = new Map<string, { resolve: (value: unknown) => void; reject: (reason: unknown) => void }>();
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls') {
                const caller = (config?.params as Record<string, string> | undefined)?.caller_name;
                if (caller) return new Promise((resolve, reject) => pending.set(caller, { resolve, reject }));
            }
            return get(url, config);
        });

        render(<MemoryRouter initialEntries={['/history']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByText('Alice')).toBeInTheDocument();
        fireEvent.click(screen.getByTitle('Filters'));
        const callerName = screen.getByPlaceholderText('Name');
        fireEvent.change(callerName, { target: { value: 'Alice' } });
        await waitFor(() => expect(pending.has('Alice')).toBe(true));
        fireEvent.change(callerName, { target: { value: 'Bob' } });
        await waitFor(() => expect(pending.has('Bob')).toBe(true));

        await act(async () => { pending.get('Alice')!.reject({ response: { data: { detail: 'Obsolete Alice failure' } } }); });
        expect(screen.queryByText('Obsolete Alice failure')).not.toBeInTheDocument();
        expect(screen.queryByRole('table')).not.toBeInTheDocument();

        await act(async () => { pending.get('Bob')!.resolve({ data: {
            calls: [{ ...callDetail, id: 'record-bob', caller_name: 'Bob' }], total: 1, total_pages: 1,
        } }); });
        expect(await screen.findByText('Bob')).toBeInTheDocument();
    });

    it('keeps the latest statistics when an older request resolves last', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        const pending = new Map<string, (value: unknown) => void>();
        const statsFor = (total: number) => ({ data: { total_calls: total, outcomes: {}, providers: {}, top_tools: {} } });
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/stats') {
                const caller = (config?.params as Record<string, string> | undefined)?.caller_name;
                if (!caller) return statsFor(5);
                return new Promise(resolve => pending.set(caller, resolve));
            }
            return get(url, config);
        });

        render(<MemoryRouter initialEntries={['/history']}><CallHistoryPage /></MemoryRouter>);
        expect(await screen.findByText('5')).toBeInTheDocument();

        fireEvent.click(screen.getByTitle('Filters'));
        const callerName = screen.getByPlaceholderText('Name');
        fireEvent.change(callerName, { target: { value: 'Alice' } });
        await waitFor(() => expect(pending.has('Alice')).toBe(true));
        fireEvent.change(callerName, { target: { value: 'Bob' } });
        await waitFor(() => expect(pending.has('Bob')).toBe(true));

        // Responses arrive in reverse order: Bob (current filter) first, then Alice (stale).
        await act(async () => { pending.get('Bob')!(statsFor(222)); });
        expect(await screen.findByText('222')).toBeInTheDocument();
        await act(async () => { pending.get('Alice')!(statsFor(111)); });

        expect(screen.getByText('222')).toBeInTheDocument();
        expect(screen.queryByText('111')).not.toBeInTheDocument();
    });

    it('keeps the empty-history message distinct from an empty filter result', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls') return { data: { calls: [], total: 0, total_pages: 1 } };
            return get(url, config);
        });
        render(<MemoryRouter initialEntries={['/history']}><CallHistoryPage /></MemoryRouter>);

        expect(await screen.findByRole('heading', { name: 'No Calls Found', level: 2 })).toBeInTheDocument();
        expect(screen.getByText('Call history will appear here once calls are made.')).toBeInTheDocument();
        fireEvent.change(screen.getByRole('textbox', { name: 'Search transcripts' }), { target: { value: 'missing' } });
        expect(await screen.findByText('No calls match your filters. Try adjusting your search criteria.')).toBeInTheDocument();
        expect(screen.queryByText('Call history will appear here once calls are made.')).not.toBeInTheDocument();
    });

    it('keeps row deletion from opening call details and leaves the row intact on cancellation', async () => {
        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Delete' }));

        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        expect(axios.delete).not.toHaveBeenCalled();
        expect(screen.queryByRole('dialog', { name: 'Call Details' })).not.toBeInTheDocument();
        expect(vi.mocked(axios.get).mock.calls.some(([url]) => url === '/api/calls/record-1')).toBe(false);
        expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument();
    });

    it.each(['table', 'detail'])('locks %s deletion, recovers on error and retries once', async (view) => {
        mocks.confirm.mockResolvedValue(true);
        let reject!: (error: Error) => void;
        let resolve!: (value: unknown) => void;
        vi.mocked(axios.delete)
            .mockReturnValueOnce(new Promise((_yes, no) => { reject = no; }))
            .mockReturnValueOnce(new Promise(yes => { resolve = yes; }));
        const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
        render(<MemoryRouter initialEntries={[view === 'detail' ? '/history?id=record-1' : '/history']}><CallHistoryPage /></MemoryRouter>);
        const remove = await screen.findByRole('button', { name: view === 'detail' ? 'Delete this call' : 'Delete' });
        act(() => { fireEvent.click(remove); fireEvent.click(remove); });
        await waitFor(() => expect(axios.delete).toHaveBeenCalledTimes(1));
        expect(mocks.confirm).toHaveBeenCalledTimes(1);
        expect(remove).toBeDisabled();
        expect(remove.querySelector('.animate-spin')).not.toBeNull();
        expect(remove).toHaveClass('disabled:opacity-50', 'disabled:cursor-not-allowed');
        if (view === 'detail') {
            expect(screen.getByRole('button', { name: 'Close call details' })).toBeDisabled();
            fireEvent.keyDown(document, { key: 'Escape' });
            expect(screen.getByRole('dialog', { name: 'Call Details' })).toBeInTheDocument();
        }
        await act(async () => reject(new Error('delete failed')));
        expect(toast.error).toHaveBeenCalledWith('Failed to delete call record');
        expect(remove).toBeEnabled();
        fireEvent.click(remove);
        await waitFor(() => expect(axios.delete).toHaveBeenCalledTimes(2));
        // A successful refresh must remove the record rather than restore a stale row.
        const previousGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, ...args) => url === '/api/calls'
            ? { data: { calls: [], total: 0, total_pages: 0 } }
            : previousGet(url, ...args));
        await act(async () => resolve({ data: { status: 'deleted' } }));
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument());
        expect(screen.queryByRole('dialog', { name: 'Call Details' })).not.toBeInTheDocument();
        consoleError.mockRestore();
    });

    it('updates the recording button name for play, pause, resume, and playback completion', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/record-1/recording') {
                return { data: { has_recording: true, filename: 'call.wav', file_size_bytes: 1024 } };
            }
            if (url === '/api/calls/record-1/recording/audio') return { data: new Blob() };
            return get(url, config);
        });
        const audio = document.createElement('audio');
        audio.src = 'blob:recording';
        const play = vi.spyOn(audio, 'play').mockResolvedValue(undefined);
        const pause = vi.spyOn(audio, 'pause').mockImplementation(() => undefined);
        vi.stubGlobal('Audio', vi.fn(function () { return audio; }));
        vi.stubGlobal('URL', class extends URL {
            static createObjectURL = vi.fn(() => 'blob:recording');
            static revokeObjectURL = vi.fn();
        });

        const { unmount } = render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>,
        );
        try {
            fireEvent.click(await screen.findByRole('button', { name: 'Play recording' }));
            const pauseButton = await screen.findByRole('button', { name: 'Pause' });
            expect(pauseButton).toHaveAttribute('title', 'Pause');
            fireEvent.click(pauseButton);
            expect(pause).toHaveBeenCalledTimes(1);
            fireEvent.click(screen.getByRole('button', { name: 'Play recording' }));
            await screen.findByRole('button', { name: 'Pause' });
            expect(play).toHaveBeenCalledTimes(2);
            fireEvent.ended(audio);
            expect(await screen.findByRole('button', { name: 'Play recording' })).toHaveAttribute('title', 'Play recording');
        } finally {
            unmount();
            vi.restoreAllMocks();
            vi.unstubAllGlobals();
        }
    });

});
