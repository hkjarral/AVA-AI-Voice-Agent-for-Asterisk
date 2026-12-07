// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import { toast } from 'sonner';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';

import AskAvaDrawer from '../components/assistant/AskAvaDrawer';
import CallHistoryPage from './CallHistoryPage';

const mocks = vi.hoisted(() => ({
    confirm: vi.fn(),
    admin: true,
    content: false,
    recovery: false,
    preferences: {} as {history?:{period?:'all'|'7d'|'15d'|'30d'};periods?:Record<string,'24h'|'7d'|'30d'|'all'>},
    savePreferences: vi.fn(),
    preferencesLoading: false,
}));
vi.mock('../auth/AuthContext', () => ({
    useAuth: () => ({
        user: { username: 'operator', is_recovery: mocks.recovery },
        isAdmin: mocks.admin,
        capabilities: mocks.admin
            ? ['calls.read', 'config.read', 'calls.content']
            : ['calls.read', 'config.read', ...(mocks.content ? ['calls.content'] : [])],
    }),
}));

vi.mock('../lib/uiPreferences',()=>({useUiPreferences:()=>({preferences:mocks.preferences,loading:mocks.preferencesLoading,error:'',saving:false,save:mocks.savePreferences,retry:vi.fn()})}));
vi.mock('axios');
vi.mock('sonner', () => ({ toast: { custom: vi.fn(), error: vi.fn() } }));
vi.mock('../hooks/useConfirmDialog', () => ({
    useConfirmDialog: () => ({ confirm: mocks.confirm }),
}));

const callDetail = {
    id: 'record-1',
    call_id: 'asterisk-1',
    caller_number: '12025550123',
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

const summaryFixture = {
    period: 'all',
    generated_at: '2026-11-28T12:00:00Z',
    total: { count: 12, bucket: 'week', buckets: [{ start: '2026-11-23T00:00:00Z', count: 12 }] },
    outcomes: { completed: 7, transferred: 1, abandoned: 1, no_response: 1, failed: 1, other: 1 },
    quality: {
        agent_hangups: 5,
        caller_hangups: 6,
        unknown_hangups: 1,
        median_turns: 4,
        median_latency_ms: 930,
        median_interruptions: 0,
        measured_calls: 11,
    },
    tools: {
        top: [{ name: 'calendar', count: 4, ok: 3, failed: 1 }],
        calls_with_tools: 4,
        excluded: ['hangup_call'],
    },
};

const LocationProbe = () => {
    const location = useLocation();
    return <div data-testid="location-search">{location.search}</div>;
};

const FullLocationProbe = () => {
    const location = useLocation();
    return (
        <div data-testid="full-location">{`${location.pathname}${location.search}${location.hash}`}</div>
    );
};

describe('CallHistoryPage deep links', () => {
    it('loads the account history period and saves later choices without replacing other groups', async () => {
        mocks.preferences={history:{period:'15d'}};
        const view=render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/calls/summary',expect.objectContaining({params:expect.objectContaining({period:'15d'})})));
        fireEvent.click(within(screen.getByRole('radiogroup',{name:'History period'})).getByRole('radio',{name:'7d'}));
        expect(mocks.savePreferences).toHaveBeenCalledWith({periods:{history:'7d'}});
        view.unmount();
        // The shared per-account period key wins over the legacy history group.
        mocks.preferences={history:{period:'15d'},periods:{history:'30d'}};
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        await waitFor(()=>expect(within(screen.getByRole('radiogroup',{name:'History period'})).getByRole('radio',{name:'30d'})).toHaveAttribute('aria-checked','true'));
    });
    it('does not replace a manually edited date with a late preference response', async () => {
        mocks.preferencesLoading=true;
        const view=render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        fireEvent.change(screen.getByLabelText('From date'),{target:{value:'2026-01-01'}});
        mocks.preferencesLoading=false;
        mocks.preferences={history:{period:'7d'}};
        view.rerender(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        await waitFor(()=>expect(screen.getByLabelText('From date')).toHaveValue('2026-01-01'));
        expect(screen.getByText('Period: custom range · set in More filters')).toBeVisible();
        expect(mocks.savePreferences).not.toHaveBeenCalled();
    });

    it('keeps an exact Dashboard-linked range instead of replacing it with an account preference', async () => {
        mocks.preferences={history:{period:'30d'}};
        const query=new URLSearchParams({outcome:'failed,error',start_date:'2026-11-27T12:00:00Z',end_date:'2026-11-28T12:00:00Z'});
        render(<MemoryRouter initialEntries={['/history?'+query]}><CallHistoryPage/></MemoryRouter>);
        await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/calls/summary',expect.objectContaining({params:expect.objectContaining({start_date:'2026-11-27T12:00:00Z',end_date:'2026-11-28T12:00:00Z'})})));
        expect(mocks.savePreferences).not.toHaveBeenCalled();
    });

    it('places cards before one filter row and privacy strip while preserving advanced controls', async () => {
        const get=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async(url,config)=>url==='/api/calls/summary'?{data:summaryFixture}:get(url,config));
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        await screen.findByText('0.93 s');
        const totalCard=screen.getByLabelText('Total calls');
        const filterRow=screen.getByLabelText('Call history filters');
        const privacy=screen.getByLabelText('Tool history privacy');
        expect(totalCard.compareDocumentPosition(filterRow)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
        expect(filterRow.compareDocumentPosition(privacy)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
        expect(screen.queryByRole('heading',{name:'Call summary'})).toBeNull();
        expect(screen.queryByRole('button',{name:'Toggle Stats'})).toBeNull();
        expect(within(filterRow).getByRole('combobox',{name:'Outcome'})).toBeVisible();
        expect(within(filterRow).getByRole('combobox',{name:'Agent'})).toBeVisible();
        expect(screen.queryByRole('combobox',{name:'Provider'})).toBeNull();
        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        const advanced=screen.getByLabelText('More call history filters');
        expect(within(advanced).getByRole('combobox',{name:'Provider'})).toBeVisible();
        expect(within(advanced).getByRole('button',{name:'Only'})).toBeVisible();
        expect(within(advanced).getByRole('button',{name:'Hide'})).toBeVisible();
        expect(within(advanced).getByRole('button',{name:'Clear'})).toBeVisible();
    });

    it('draws 52 accent weekly bars with human-dated titles and no help glyphs',async()=>{
        const get=vi.mocked(axios.get).getMockImplementation()!;
        const buckets=Array.from({length:52},(_,i)=>({start:new Date(Date.UTC(2025,0,6+i*7)).toISOString(),count:i+1}));
        vi.mocked(axios.get).mockImplementation(async(url,config)=>url==='/api/calls/summary'?{data:{...summaryFixture,total:{count:1378,bucket:'week',buckets}}}:get(url,config));
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        await screen.findByText('0.93 s');
        const chart=screen.getByRole('img',{name:'Recorded calls per week'});
        expect(chart).toHaveClass('grid','w-full','min-w-0','max-w-full');
        expect(chart.children).toHaveLength(52);
        expect(chart.children[0]).toHaveAttribute('title','6–12 Jan · 1 call');
        expect(chart.querySelector('[aria-hidden="true"]')).toHaveClass('bg-brand-text');
        expect(within(chart).queryAllByRole('button')).toHaveLength(0);
        const total=screen.getByLabelText('Total calls');
        expect(within(total).getByText('1,378')).toBeVisible();
        expect(within(total).getByText('Recorded')).toBeVisible();
        expect(within(total).getByText('Calls per week')).toBeVisible();
        expect(within(total).getByText('Since first call · 6 Jan 2025 · busiest week 29 Dec 2025 – 4 Jan 2026 · 52 calls')).toBeVisible();
        expect(total.textContent).not.toMatch(/T00:00/);
    });
    it('uses the accepted hang-up and median exchange copy without changing the metric',async()=>{
        const get=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async(url,config)=>url==='/api/calls/summary'?{data:summaryFixture}:get(url,config));
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        expect(await screen.findByText('Caller hung up 55%')).toBeVisible();
        expect(screen.getByText('45% AVA hung up')).toBeVisible();
        expect(screen.queryByRole('button',{name:'Who hung up help'})).toBeNull();
        const quality=screen.getByLabelText('Conversation quality');
        expect(within(quality).queryAllByRole('button')).toHaveLength(0);
        expect(within(quality).getByText("Interruptions: caller spoke over AVA. Latency: AVA's first reply after the caller stops.")).toBeVisible();
        expect(within(quality).getByText('Exchanges (median)')).toBeVisible();expect(within(quality).getByText('4')).toBeVisible();
        // Shared card figures carry no help glyph (R3).
        expect(within(quality).queryByRole('button',{name:'Exchanges (median) help'})).toBeNull();
    });

    it('drives the summary and list with one period and preserves other filters', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) =>
            url === '/api/calls/summary' ? { data: summaryFixture } : get(url, config)
        );
        render(
            <MemoryRouter>
                <CallHistoryPage />
            </MemoryRouter>
        );
        await screen.findByText('0.93 s');
        fireEvent.click(within(screen.getByRole('radiogroup',{name:'History period'})).getByRole('radio',{name:'7d'}));
        await waitFor(() =>
            expect(axios.get).toHaveBeenCalledWith(
                '/api/calls/summary',
                expect.objectContaining({
                    params: expect.objectContaining({
                        period: '7d',
                        start_date: expect.any(String),
                        end_date: expect.any(String),
                    }),
                })
            )
        );
        const latest = (url: string) =>
            vi
                .mocked(axios.get)
                .mock.calls.filter(([path]) => path === url)
                .slice(-1)[0]?.[1]?.params as Record<string, string>;
        expect(latest('/api/calls').start_date).toBe(latest('/api/calls/summary').start_date);
        expect(latest('/api/calls').end_date).toBe(latest('/api/calls/summary').end_date);
        fireEvent.click(screen.getByRole('button', { name: '1 Failed' }));
        await waitFor(() =>
            expect(latest('/api/calls')).toMatchObject({ outcome: 'failed,error' })
        );
        expect(latest('/api/calls/summary')).toMatchObject({
            period: '7d',
            outcome: 'failed,error',
        });
        fireEvent.click(screen.getByRole('button', { name: 'Show calls that used tools →' }));
        await waitFor(() =>
            expect(latest('/api/calls/summary')).toMatchObject({
                has_tool_calls: 'true',
                outcome: 'failed,error',
            })
        );
    });

    it('always offers Last 24h and sends its exact rolling day to list and summary', async () => {
        render(
            <MemoryRouter>
                <CallHistoryPage />
            </MemoryRouter>
        );
        const chips=screen.getByRole('radiogroup',{name:'History period'});
        expect(within(chips).getAllByRole('radio').map(button=>button.textContent)).toEqual(['24h','7d','30d','All']);
        expect(within(chips).getByRole('radio',{name:'All'})).toHaveAttribute('aria-checked','true');
        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        fireEvent.click(screen.getByRole('button',{name:'Last 24h'}));
        expect(within(chips).getByRole('radio',{name:'24h'})).toHaveAttribute('aria-checked','true');
        expect(screen.getByText('Period: last 24 hours · set on the Total calls card')).toBeVisible();
        expect(mocks.savePreferences).toHaveBeenCalledWith({periods:{history:'24h'}});
        const latest = (url: string) =>
            vi
                .mocked(axios.get)
                .mock.calls.filter(([path]) => path === url)
                .slice(-1)[0]?.[1]?.params as Record<string, string>;
        await waitFor(() => expect(latest('/api/calls/summary')).toMatchObject({ period: '24h' }));
        expect(latest('/api/calls').start_date).toBe(latest('/api/calls/summary').start_date);
        expect(latest('/api/calls').end_date).toBe(latest('/api/calls/summary').end_date);
        expect(
            Date.parse(latest('/api/calls').end_date) - Date.parse(latest('/api/calls').start_date)
        ).toBe(86400000);
    });

    it('preserves manual dates as custom without clamping summary to a main period', async () => {
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        fireEvent.change(screen.getByLabelText('From date'),{target:{value:'2026-01-01'}});
        fireEvent.change(screen.getByLabelText('To date'),{target:{value:'2026-02-01'}});
        await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/calls/summary',expect.objectContaining({params:expect.objectContaining({period:'all',start_date:'2026-01-01',end_date:'2026-02-01'})})));
        expect(screen.getByText('Period: custom range · set in More filters')).toBeVisible();
        expect(within(screen.getByRole('radiogroup',{name:'History period'})).getAllByRole('radio').every(button=>button.getAttribute('aria-checked')==='false')).toBe(true);
        expect(mocks.savePreferences).not.toHaveBeenCalled();
    });

    it('never presents average latency as median when the median is missing', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) =>
            url === '/api/calls/summary'
                ? {
                      data: {
                          ...summaryFixture,
                          quality: { ...summaryFixture.quality, median_latency_ms: null },
                      },
                  }
                : get(url, config)
        );
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByText('Unavailable')).toBeVisible();
        expect(screen.queryByText('0.60s')).not.toBeInTheDocument();
    });

    it('clicking a transcript turn loads audio and seeks to its recorded offset', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/record-1')
                return {
                    data: {
                        ...callDetail,
                        conversation_history: [
                            { role: 'user', content: 'A recorded turn', at_ms: 7000 },
                        ],
                    },
                };
            if (url === '/api/calls/record-1/recording')
                return {
                    data: { has_recording: true, filename: 'call.wav', file_size_bytes: 1000 },
                };
            if (url === '/api/calls/record-1/recording/audio') return { data: new Blob() };
            return get(url, config);
        });
        const audio = document.createElement('audio');
        vi.spyOn(audio, 'play').mockResolvedValue(undefined);
        vi.spyOn(audio, 'pause').mockImplementation(() => {});
        vi.stubGlobal(
            'Audio',
            vi.fn(function () {
                return audio;
            })
        );
        vi.stubGlobal(
            'URL',
            class extends URL {
                static createObjectURL = vi.fn(() => 'blob:turn');
                static revokeObjectURL = vi.fn();
            }
        );
        const view = render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        try {
            fireEvent.click(await screen.findByRole('tab', { name: 'Transcript' }));
            fireEvent.click(await screen.findByRole('button', { name: 'A recorded turn' }));
            await waitFor(() => expect(audio.play).toHaveBeenCalled());
            fireEvent.loadedMetadata(audio);
            expect(audio.currentTime).toBe(7);
        } finally {
            view.unmount();
            vi.restoreAllMocks();
            vi.unstubAllGlobals();
        }
    });

    it('does not expose Transcript or request a recording without content access', async () => {
        mocks.admin = false;
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        await screen.findByRole('tab', { name: 'Details' });
        expect(screen.queryByRole('tab', { name: 'Transcript' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Delete this call' })).not.toBeInTheDocument();
        expect(vi.mocked(axios.get).mock.calls.some(([url]) => url.endsWith('/recording'))).toBe(
            false
        );
    });

    it('uses the five S3 columns and keeps deletion inside the dialog', async () => {
        render(
            <MemoryRouter>
                <CallHistoryPage />
            </MemoryRouter>
        );
        await screen.findByText('Alice');
        expect(screen.getAllByRole('columnheader').map(el => el.textContent)).toEqual([
            'Caller / time',
            'Agent',
            'Duration',
            'Outcome',
            'Review',
        ]);
        expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        expect(await screen.findByRole('button', { name: 'Delete this call' })).toBeVisible();
        expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute(
            'aria-selected',
            'true'
        );
        expect(screen.queryByRole('tab', { name: 'Transcript' })).not.toBeInTheDocument();
    });

    it('applies Dashboard failure and UTC-window filters to both list and statistics', async () => {
        const since = '2026-01-01T10:30:00+00:00',
            until = '2026-01-02T10:30:00+00:00';
        const params = new URLSearchParams({
            outcome: 'failed,error,abandoned',
            start_date: since,
            end_date: until,
        });
        render(
            <MemoryRouter initialEntries={['/history?' + params]}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        await waitFor(() =>
            expect(axios.get).toHaveBeenCalledWith(
                '/api/calls',
                expect.objectContaining({
                    params: expect.objectContaining({
                        outcome: 'failed,error,abandoned',
                        start_date: since,
                        end_date: until,
                    }),
                })
            )
        );
        await waitFor(() =>
            expect(axios.get).toHaveBeenCalledWith(
                '/api/calls/summary',
                expect.objectContaining({
                    params: expect.objectContaining({
                        outcome: 'failed,error,abandoned',
                        start_date: since,
                        end_date: until,
                    }),
                })
            )
        );
    });

    beforeEach(() => {
        vi.clearAllMocks();
        mocks.admin = true;
        mocks.content = false;
        mocks.recovery = false;
        mocks.preferences = {};
        mocks.preferencesLoading = false;
        mocks.savePreferences.mockResolvedValue(true);
        mocks.confirm.mockResolvedValue(false);
        vi.mocked(axios.get).mockImplementation(async url => {
            if (url === '/api/calls') {
                return { data: { calls: [callDetail], total: 51, total_pages: 2 } };
            }
            if (url === '/api/calls/summary') return { data: null };
            if (url === '/api/calls/record-1/details') return { data: null };
            if (url === '/api/calls/summary') return { data: null };
            if (url === '/api/calls/redaction-policy') {
                return {
                    data: {
                        configured_mode: 'show_routing',
                        configured_value_valid: true,
                        pending_restart: true,
                        modes: {
                            strict: 'Redact credentials, caller data, free text, and routing details.',
                            show_routing:
                                'Show destinations and extensions while redacting credentials and caller data.',
                            off: 'Persist in-call tool diagnostics verbatim.',
                        },
                    },
                };
            }
            if (url === '/api/calls/filters') {
                return { data: { providers: [], pipelines: [], contexts: [], outcomes: [] } };
            }
            if (url === '/api/calls/asterisk-1/compare')
                return {
                    data: {
                        other_call_id: 'earlier',
                        basis: 'legacy record',
                        differences: [
                            { field: 'providers.demo.api_key', other: 'changed', this: 'changed' },
                        ],
                        revisions_between: [
                            {
                                rev: 4,
                                ts: '2026-07-19T20:00:00Z',
                                summary: 'Provider setting updated',
                            },
                        ],
                    },
                };
            if (url === '/api/calls/asterisk-1/stages') {
                const names = [
                    'reached',
                    'greeting',
                    'caller_audio',
                    'speech_recognised',
                    'reply_generated',
                    'reply_spoken',
                    'tools',
                    'transfer',
                    'hangup',
                ];
                return {
                    data: {
                        stages: names.map((name, i) => ({
                            name,
                            status: i === 1 ? 'failed' : 'unknown',
                            detail:
                                i === 1
                                    ? 'provider setup: authentication'
                                    : 'no recorded observation',
                            source: i === 1 ? 'provider' : null,
                            at_ms: i === 1 ? 0 : null,
                        })),
                        explain: {
                            failing_stage: 'greeting',
                            legacy: false,
                            not_observed: ['caller_audio'],
                            evidence: ['provider rejected authentication'],
                            next_step: 'Verify the configured provider key.',
                        },
                    },
                };
            }
            if (url === '/api/agents') return { data: [] };
            if (url === '/api/calls/record-1') return { data: callDetail };
            if (url === '/api/calls/record-1/notes') return { data: { notes: [] } };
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

    it.each([
        ['/history', true],
        ['/history?id=record-1', false],
    ] as const)(
        'opens operator notes at the normal call detail entry %s',
        async (url, clickRow) => {
            mocks.admin = clickRow;
            mocks.content = true;
            render(
                <MemoryRouter initialEntries={[url]}>
                    <CallHistoryPage />
                </MemoryRouter>
            );
            if (clickRow) fireEvent.click(await screen.findByText('Alice'));
            expect(await screen.findByRole('heading', { name: 'Call notes' })).toBeVisible();
            expect(await screen.findByText('No notes on this call yet.')).toBeVisible();
        }
    );

    it.each([
        [true, true],
        [false, false],
    ])(
        'does not load call notes without a named content session (admin %s, recovery %s)',
        async (admin, recovery) => {
            mocks.admin = admin;
            mocks.recovery = recovery;
            render(
                <MemoryRouter initialEntries={['/history?id=record-1']}>
                    <CallHistoryPage />
                </MemoryRouter>
            );
            expect(await screen.findByRole('heading', { name: 'What happened', hidden: true })).toBeInTheDocument();
            expect(screen.queryByRole('heading', { name: 'Call notes' })).toBeNull();
            expect(vi.mocked(axios.get).mock.calls.some(([path]) => path.endsWith('/notes'))).toBe(
                false
            );
        }
    );

    it('identifies a system phone call in the history row and its details', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        const phone = {
            ...callDetail,
            context_name: null,
            routing_method: 'system_phone',
            provider_name: 'call_ava',
        };
        vi.mocked(axios.get).mockImplementation(async (url, options) => {
            if (url === '/api/calls') return { data: { calls: [phone], total: 1, total_pages: 1 } };
            if (url === '/api/calls/record-1') return { data: phone };
            return originalGet(url, options);
        });
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByRole('heading', { name: 'What happened', hidden: true })).toBeInTheDocument();
        expect(screen.getAllByText('Call AVA · System call')).toHaveLength(3);
        expect(screen.queryByRole('heading', { name: 'Call notes' })).toBeNull();
        expect(vi.mocked(axios.get).mock.calls.some(([path]) => path.endsWith('/notes'))).toBe(
            false
        );
        expect(screen.queryByText('system_phone')).toBeNull();
    });

    it.each([false, true])(
        'explains a masked call as a viewer and retains recorded stages on error (%s)',
        async fails => {
            mocks.admin = false;
            const get = vi.mocked(axios.get).getMockImplementation()!;
            vi.mocked(axios.get).mockImplementation(async (url, options) => {
                if (url === '/api/calls/record-1')
                    return {
                        data: {
                            ...callDetail,
                            caller_number: '••••0123',
                            caller_name: null,
                            conversation_history: undefined,
                        },
                    };
                return get(url, options);
            });
            if (fails) vi.mocked(axios.post).mockRejectedValue(new Error('private failure detail'));
            else
                vi.mocked(axios.post).mockResolvedValue({
                    data: {
                        text: 'Call from ••••0123 ended.',
                        evidence: ['Greeting finished'],
                        not_observed: ['Caller speech'],
                        model: null,
                        disclosure: 'No model was used.',
                    },
                });
            render(
                <MemoryRouter initialEntries={['/history?id=record-1']}>
                    <CallHistoryPage />
                    <AskAvaDrawer />
                </MemoryRouter>
            );
            const button = await screen.findByRole('button', { name: 'Explain this call' });
            expect(screen.queryByRole('button', { name: 'Delete this call' })).toBeNull();
            expect(screen.queryByLabelText('Search transcripts')).toBeNull();
            fireEvent.click(button);
            expect(axios.post).toHaveBeenCalledWith(
                '/api/assistant/ask',
                { question: 'Explain this call', call_id: 'asterisk-1' },
                expect.objectContaining({ signal: expect.any(AbortSignal) })
            );
            if (fails) {
                expect(
                    await screen.findByText('Could not get an answer. Try again.')
                ).toBeVisible();
                expect(screen.queryByText('private failure detail')).toBeNull();
            } else {
                for (const label of [
                    'Call from ••••0123 ended.',
                    'Greeting finished',
                    'What could not be observed',
                    'Caller speech',
                    'No model was used.',
                ])
                    expect(await screen.findByText(label)).toBeVisible();
            }
            expect(
                await screen.findByRole('heading', { name: 'What happened', hidden: true })
            ).toBeInTheDocument();
            expect(
                vi.mocked(axios.get).mock.calls.some(([url]) => url.endsWith('/recording'))
            ).toBe(false);
        }
    );

    it('loads only scoped logs on demand for a viewer with call content access', async () => {
        mocks.admin = false;
        mocks.content = true;
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, options) =>
            url === '/api/support/call-logs'
                ? {
                      data: {
                          found: true,
                          available: true,
                          events: [
                              {
                                  ts: '12:00',
                                  level: 'info',
                                  category: 'engine',
                                  message: 'Greeting played',
                              },
                          ],
                      },
                  }
                : get(url, options)
        );
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        const open = await screen.findByRole('button', { name: 'View call logs' });
        expect(screen.queryByText('Troubleshoot')).toBeNull();
        expect(
            vi.mocked(axios.get).mock.calls.some(([url]) => url === '/api/support/call-logs')
        ).toBe(false);
        fireEvent.click(open);
        expect(await screen.findByText('Greeting played')).toBeVisible();
        expect(axios.get).toHaveBeenCalledWith(
            '/api/support/call-logs',
            expect.objectContaining({ params: { call_id: 'asterisk-1', limit: 50 } })
        );
    });

    it('keeps the stage timeline and comparison on their own Timeline tab', async () => {
        render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        const tabs = await screen.findAllByRole('tab');
        expect(tabs.map(t => t.textContent)).toEqual(['Details', 'Timeline']);
        expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute('aria-selected', 'true');
        expect(await screen.findByRole('heading', { name: 'What happened', hidden: true })).not.toBeVisible();
        fireEvent.click(screen.getByRole('tab', { name: 'Timeline' }));
        expect(screen.getByRole('tab', { name: 'Timeline' })).toHaveAttribute('aria-selected', 'true');
        expect(await screen.findByRole('heading', { name: 'What happened' })).toBeVisible();
        expect(
            await screen.findByRole('heading', { name: 'Compared with the last good call' })
        ).toBeVisible();
    });

    it('shows nine observed stages and explains the failure on the call detail', async () => {
        render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=timeline']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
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
            return {
                data: {
                    stages: [
                        {
                            name: 'reached',
                            status: 'unknown',
                            source: null,
                            at_ms: null,
                            detail: 'recorded before the call was fully set up',
                        },
                        {
                            name: 'greeting',
                            status: 'unknown',
                            source: null,
                            at_ms: null,
                            detail: 'no recorded observation',
                        },
                    ],
                    explain: {
                        legacy: true,
                        evidence: [],
                        not_observed: ['reached', 'greeting'],
                        next_step: 'Check the dialplan.',
                        failing_stage: null,
                    },
                },
            };
        });
        render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=timeline']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByText('Recorded before 8.0: limited detail')).toBeVisible();
        expect(screen.getByText('recorded before the call was fully set up')).toBeVisible();
        expect(screen.getAllByText('Not enough information')).toHaveLength(1);
    });

    it('labels the basis for a successful comparison and links its revisions', async () => {
        render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=timeline']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(
            await screen.findByRole('heading', { name: 'Compared with the last good call' })
        ).toBeVisible();
        expect(await screen.findByText(/legacy record/)).toBeVisible();
        expect(screen.getByText('Changed between calls')).toBeVisible();
        expect(screen.getByRole('link', { name: /Provider setting updated/ })).toHaveAttribute(
            'href',
            '/changes?rev=4'
        );
    });

    it('shows an explicit empty comparison when no earlier successful call qualifies', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url !== '/api/calls/asterisk-1/compare') return originalGet(url, config);
            return {
                data: { other_call_id: null, basis: null, differences: [], revisions_between: [] },
            };
        });
        render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=timeline']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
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

        expect(await screen.findByRole('dialog', { name: /12025550123/ })).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Close call details' }));

        await waitFor(() =>
            expect(screen.queryByRole('dialog', { name: /12025550123/ })).not.toBeInTheDocument()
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

        const dialog = await screen.findByRole('dialog', { name: /12025550123/ });
        await waitFor(() => expect(dialog).toHaveFocus());

        await screen.findByRole('link', { name: /Provider setting updated/, hidden: true });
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

        await screen.findByRole('dialog', { name: /12025550123/ });
        fireEvent.click(screen.getAllByRole('button', { name: 'Open logs for this call' })[0]);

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

        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        fireEvent.change(screen.getByLabelText('Metadata field'), {
            target: { value: 'customer_tier' },
        });
        fireEvent.change(screen.getByLabelText('Metadata value (exact)'), {
            target: { value: 'gold' },
        });

        await waitFor(() => {
            const callsRequest = vi
                .mocked(axios.get)
                .mock.calls.filter(([url]) => url === '/api/calls')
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
        expect(await screen.findByRole('button', { name: 'Page 2' })).toHaveAttribute('aria-current', 'page');
        expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Previous page' })).toBeEnabled();

        fireEvent.click(screen.getByRole('button', { name: 'More filters ▾' }));
        fireEvent.change(screen.getByLabelText('Metadata field'), {
            target: { value: 'customer_tier' },
        });

        await waitFor(() => expect(screen.getByRole('button', { name: 'Page 1' })).toHaveAttribute('aria-current', 'page'));
        await waitFor(() => {
            const callsRequest = vi
                .mocked(axios.get)
                .mock.calls.filter(([url]) => url === '/api/calls')
                .slice(-1)[0];
            expect(callsRequest?.[1]).toMatchObject({ params: { page: 1 } });
        });
    });

    it('hides selected outcomes in the list, the stats and the exports', async () => {
        const defaultGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/filters') {
                return {
                    data: {
                        providers: [],
                        pipelines: [],
                        contexts: [],
                        outcomes: ['completed', 'abandoned'],
                    },
                };
            }
            if (typeof url === 'string' && url.startsWith('/api/calls/export/'))
                return { data: new Blob() };
            return defaultGet(url, config);
        });
        window.URL.createObjectURL = vi.fn(() => 'blob:test');
        window.URL.revokeObjectURL = vi.fn();
        const downloadClick = vi
            .spyOn(HTMLAnchorElement.prototype, 'click')
            .mockImplementation(() => {});

        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );

        fireEvent.click(await screen.findByRole('button',{name:'More filters ▾'}));
        fireEvent.click(screen.getByRole('button', { name: 'Hide' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Abandoned' }));
        expect(screen.getByRole('combobox',{name:'Outcome'})).toHaveValue('__advanced');
        expect(screen.getByRole('option',{name:'Outcome · Hiding selected'})).toBeVisible();

        const lastParams = (url: string) =>
            vi
                .mocked(axios.get)
                .mock.calls.filter(([u]) => u === url)
                .slice(-1)[0]?.[1]?.params as Record<string, string>;
        await waitFor(() => {
            expect(lastParams('/api/calls')).toMatchObject({
                exclude_outcome: 'abandoned',
                page: 1,
            });
            expect(lastParams('/api/calls/summary')).toMatchObject({
                exclude_outcome: 'abandoned',
            });
        });
        expect(lastParams('/api/calls')).not.toHaveProperty('outcome');

        fireEvent.click(screen.getByText('Export ▾'));
        fireEvent.click(screen.getByRole('button', { name: /CSV/ }));
        await waitFor(() => {
            expect(lastParams('/api/calls/export/csv')).toEqual({ exclude_outcome: 'abandoned' });
        });
        downloadClick.mockRestore();

        fireEvent.click(screen.getAllByRole('button',{name:'Clear'})[0]);
        await waitFor(() => {
            expect(lastParams('/api/calls/summary')).toEqual({ period: 'all' });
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

        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByText('Alice')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        const callerName = screen.getByPlaceholderText('Caller name');
        fireEvent.change(callerName, { target: { value: 'Alice' } });
        await waitFor(() => expect(pending.has('Alice')).toBe(true));
        fireEvent.change(callerName, { target: { value: 'Bob' } });
        await waitFor(() => expect(pending.has('Bob')).toBe(true));

        await act(async () => {
            pending.get('Bob')!({
                data: {
                    calls: [{ ...callDetail, id: 'record-bob', caller_name: 'Bob' }],
                    total: 1,
                    total_pages: 1,
                },
            });
        });
        expect(await screen.findByText('Bob')).toBeInTheDocument();
        await act(async () => {
            pending.get('Alice')!({ data: { calls: [callDetail], total: 51, total_pages: 3 } });
        });

        expect(screen.getByText('Bob')).toBeInTheDocument();
        expect(screen.queryByText('Alice')).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Page 1' })).toHaveAttribute('aria-current', 'page');
        expect(screen.queryByRole('button', { name: 'Page 2' })).toBeNull();
        expect(screen.getByText('Showing 1–1 of 1 recorded calls · all time')).toBeInTheDocument();
    });

    it('ignores an older list failure while the current request is still loading', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        const pending = new Map<
            string,
            { resolve: (value: unknown) => void; reject: (reason: unknown) => void }
        >();
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls') {
                const caller = (config?.params as Record<string, string> | undefined)?.caller_name;
                if (caller)
                    return new Promise((resolve, reject) =>
                        pending.set(caller, { resolve, reject })
                    );
            }
            return get(url, config);
        });

        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByText('Alice')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        const callerName = screen.getByPlaceholderText('Caller name');
        fireEvent.change(callerName, { target: { value: 'Alice' } });
        await waitFor(() => expect(pending.has('Alice')).toBe(true));
        fireEvent.change(callerName, { target: { value: 'Bob' } });
        await waitFor(() => expect(pending.has('Bob')).toBe(true));

        await act(async () => {
            pending
                .get('Alice')!
                .reject({ response: { data: { detail: 'Obsolete Alice failure' } } });
        });
        expect(screen.queryByText('Obsolete Alice failure')).not.toBeInTheDocument();
        expect(screen.queryByRole('table')).not.toBeInTheDocument();

        await act(async () => {
            pending.get('Bob')!.resolve({
                data: {
                    calls: [{ ...callDetail, id: 'record-bob', caller_name: 'Bob' }],
                    total: 1,
                    total_pages: 1,
                },
            });
        });
        expect(await screen.findByText('Bob')).toBeInTheDocument();
    });

    it('keeps the latest statistics when an older request resolves last', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        const pending = new Map<string, (value: unknown) => void>();
        const statsFor = (total: number) => ({
            data: {
                period: 'all',
                generated_at: new Date().toISOString(),
                total: { count: total, bucket: 'week', buckets: [] },
                outcomes: {},
                quality: {},
                tools: { top: [] },
            },
        });
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/summary') {
                const caller = (config?.params as Record<string, string> | undefined)?.caller_name;
                if (!caller) return statsFor(5);
                return new Promise(resolve => pending.set(caller, resolve));
            }
            return get(url, config);
        });

        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findAllByText('5')).toBeTruthy();

        fireEvent.click(screen.getByRole('button',{name:'More filters ▾'}));
        const callerName = screen.getByPlaceholderText('Caller name');
        fireEvent.change(callerName, { target: { value: 'Alice' } });
        await waitFor(() => expect(pending.has('Alice')).toBe(true));
        fireEvent.change(callerName, { target: { value: 'Bob' } });
        await waitFor(() => expect(pending.has('Bob')).toBe(true));

        // Responses arrive in reverse order: Bob (current filter) first, then Alice (stale).
        await act(async () => {
            pending.get('Bob')!(statsFor(222));
        });
        expect(await screen.findAllByText('222')).toBeTruthy();
        await act(async () => {
            pending.get('Alice')!(statsFor(111));
        });

        expect(screen.getAllByText('222')).toBeTruthy();
        expect(screen.queryByText('111')).not.toBeTruthy();
    });

    it('keeps the empty-history message distinct from an empty filter result', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls') return { data: { calls: [], total: 0, total_pages: 1 } };
            return get(url, config);
        });
        render(
            <MemoryRouter initialEntries={['/history']}>
                <CallHistoryPage />
            </MemoryRouter>
        );

        expect(
            await screen.findByRole('heading', { name: 'No calls found', level: 2 })
        ).toBeInTheDocument();
        expect(
            screen.getByText('Call history will appear here once calls are made.')
        ).toBeInTheDocument();
        fireEvent.change(screen.getByRole('searchbox', { name: 'Search transcripts' }), {
            target: { value: 'missing' },
        });
        expect(
            await screen.findByText(
                'No calls match your filters. Try adjusting your search criteria.'
            )
        ).toBeInTheDocument();
        expect(
            screen.queryByText('Call history will appear here once calls are made.')
        ).not.toBeInTheDocument();
    });

    it('shows the Asterisk call ID in the details header with a copy button', async () => {
        render(
            <MemoryRouter>
                <CallHistoryPage />
            </MemoryRouter>
        );
        fireEvent.click(await screen.findByRole('button', { name: 'Details' }));
        await screen.findByRole('dialog');
        const header = document.getElementById('call-details-title')!.parentElement!;
        expect(within(header).getByText('Call ID')).toBeInTheDocument();
        expect(within(header).getByText('asterisk-1')).toBeInTheDocument();
        expect(within(header).getByRole('button', { name: 'Copy call ID' })).toBeInTheDocument();
    });

    it('keeps deletion in the dialog and leaves it open on cancellation', async () => {
        render(
            <MemoryRouter>
                <CallHistoryPage />
            </MemoryRouter>
        );
        fireEvent.click(await screen.findByRole('button', { name: 'Details' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Delete this call' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        expect(axios.delete).not.toHaveBeenCalled();
        expect(screen.getByRole('dialog')).toBeVisible();
        expect(mocks.confirm).toHaveBeenCalledWith(
            expect.objectContaining({
                title: 'Delete this call?',
                description:
                    'The record, transcript and recording link are removed. This cannot be undone.',
            })
        );
    });

    it.each(['detail'])('locks %s deletion, recovers on error and retries once', async view => {
        mocks.confirm.mockResolvedValue(true);
        let reject!: (error: Error) => void;
        let resolve!: (value: unknown) => void;
        vi.mocked(axios.delete)
            .mockReturnValueOnce(
                new Promise((_yes, no) => {
                    reject = no;
                })
            )
            .mockReturnValueOnce(
                new Promise(yes => {
                    resolve = yes;
                })
            );
        const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
        render(
            <MemoryRouter
                initialEntries={[view === 'detail' ? '/history?id=record-1' : '/history']}
            >
                <CallHistoryPage />
            </MemoryRouter>
        );
        const remove = await screen.findByRole('button', { name: 'Delete this call' });
        act(() => {
            fireEvent.click(remove);
            fireEvent.click(remove);
        });
        await waitFor(() => expect(axios.delete).toHaveBeenCalledTimes(1));
        expect(mocks.confirm).toHaveBeenCalledTimes(1);
        expect(remove).toBeDisabled();
        expect(remove.querySelector('.animate-spin')).not.toBeNull();
        expect(remove).toHaveClass('disabled:opacity-50', 'disabled:cursor-not-allowed');
        if (view === 'detail') {
            expect(screen.getByRole('button', { name: 'Close call details' })).toBeDisabled();
            fireEvent.keyDown(document, { key: 'Escape' });
            expect(screen.getByRole('dialog', { name: /12025550123/ })).toBeInTheDocument();
        }
        await act(async () => reject(new Error('delete failed')));
        expect(toast.error).toHaveBeenCalledWith('Failed to delete call record');
        expect(remove).toBeEnabled();
        fireEvent.click(remove);
        await waitFor(() => expect(axios.delete).toHaveBeenCalledTimes(2));
        // A successful refresh must remove the record rather than restore a stale row.
        const previousGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, ...args) =>
            url === '/api/calls'
                ? { data: { calls: [], total: 0, total_pages: 0 } }
                : previousGet(url, ...args)
        );
        await act(async () => resolve({ data: { status: 'deleted' } }));
        await waitFor(() =>
            expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()
        );
        expect(screen.queryByRole('dialog', { name: /12025550123/ })).not.toBeInTheDocument();
        consoleError.mockRestore();
    });

    it('updates the recording button name for play, pause, resume, and playback completion', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/record-1/recording') {
                return {
                    data: { has_recording: true, filename: 'call.wav', file_size_bytes: 1024 },
                };
            }
            if (url === '/api/calls/record-1/recording/audio') return { data: new Blob() };
            return get(url, config);
        });
        const audio = document.createElement('audio');
        audio.src = 'blob:recording';
        const play = vi.spyOn(audio, 'play').mockResolvedValue(undefined);
        const pause = vi.spyOn(audio, 'pause').mockImplementation(() => undefined);
        vi.stubGlobal(
            'Audio',
            vi.fn(function () {
                return audio;
            })
        );
        vi.stubGlobal(
            'URL',
            class extends URL {
                static createObjectURL = vi.fn(() => 'blob:recording');
                static revokeObjectURL = vi.fn();
            }
        );

        const { unmount } = render(
            <MemoryRouter initialEntries={['/history?id=record-1']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        try {
            fireEvent.click(await screen.findByRole('tab', { name: 'Transcript' }));
            fireEvent.click(await screen.findByRole('button', { name: 'Play recording' }));
            const pauseButton = await screen.findByRole('button', { name: 'Pause' });
            expect(pauseButton).toHaveAttribute('title', 'Pause');
            fireEvent.click(pauseButton);
            expect(pause).toHaveBeenCalledTimes(1);
            fireEvent.click(screen.getByRole('button', { name: 'Play recording' }));
            await screen.findByRole('button', { name: 'Pause' });
            expect(play).toHaveBeenCalledTimes(2);
            fireEvent.ended(audio);
            expect(await screen.findByRole('button', { name: 'Play recording' })).toHaveAttribute(
                'title',
                'Play recording'
            );
        } finally {
            unmount();
            vi.restoreAllMocks();
            vi.unstubAllGlobals();
        }
    });
    it('honours explicit incoming Details and Transcript links when content exists', async () => {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) =>
            url === '/api/calls/record-1'
                ? {
                      data: {
                          ...callDetail,
                          conversation_history: [
                              { role: 'assistant', content: 'Recorded greeting' },
                          ],
                      },
                  }
                : get(url, config)
        );
        const view = render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=details']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByRole('tab', { name: 'Transcript' })).toHaveAttribute(
            'aria-selected',
            'false'
        );
        expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute(
            'aria-selected',
            'true'
        );
        view.unmount();
        render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=transcript']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByRole('tab', { name: 'Transcript' })).toHaveAttribute(
            'aria-selected',
            'true'
        );
        expect(screen.getByText('Recorded greeting')).toBeVisible();
    });
    it('renders captured call history API responses with real nullable timeline fields', async () => {
        // Captured from the real local call history API synthetic TestClient fixture (not a spec DTO).
        const actualSummary = {
            period: 'all',
            generated_at: '2026-11-26T12:30:00+00:00',
            total: {
                count: 60,
                bucket: 'week',
                buckets: [
                    { start: '2025-12-01T00:00:00+00:00', count: 0 },
                    { start: '2025-12-08T00:00:00+00:00', count: 0 },
                    { start: '2025-12-15T00:00:00+00:00', count: 0 },
                    { start: '2025-12-22T00:00:00+00:00', count: 0 },
                    { start: '2025-12-29T00:00:00+00:00', count: 0 },
                    { start: '2026-01-05T00:00:00+00:00', count: 0 },
                    { start: '2026-01-12T00:00:00+00:00', count: 0 },
                    { start: '2026-01-19T00:00:00+00:00', count: 0 },
                    { start: '2026-01-26T00:00:00+00:00', count: 0 },
                    { start: '2026-02-02T00:00:00+00:00', count: 0 },
                    { start: '2026-02-09T00:00:00+00:00', count: 0 },
                    { start: '2026-02-16T00:00:00+00:00', count: 0 },
                    { start: '2026-02-23T00:00:00+00:00', count: 0 },
                    { start: '2026-03-02T00:00:00+00:00', count: 0 },
                    { start: '2026-03-09T00:00:00+00:00', count: 0 },
                    { start: '2026-03-16T00:00:00+00:00', count: 0 },
                    { start: '2026-03-23T00:00:00+00:00', count: 0 },
                    { start: '2026-03-30T00:00:00+00:00', count: 0 },
                    { start: '2026-04-06T00:00:00+00:00', count: 0 },
                    { start: '2026-04-13T00:00:00+00:00', count: 0 },
                    { start: '2026-04-20T00:00:00+00:00', count: 0 },
                    { start: '2026-04-27T00:00:00+00:00', count: 0 },
                    { start: '2026-05-04T00:00:00+00:00', count: 0 },
                    { start: '2026-05-11T00:00:00+00:00', count: 0 },
                    { start: '2026-05-18T00:00:00+00:00', count: 0 },
                    { start: '2026-05-25T00:00:00+00:00', count: 0 },
                    { start: '2026-06-01T00:00:00+00:00', count: 0 },
                    { start: '2026-06-08T00:00:00+00:00', count: 0 },
                    { start: '2026-06-15T00:00:00+00:00', count: 0 },
                    { start: '2026-06-22T00:00:00+00:00', count: 0 },
                    { start: '2026-06-29T00:00:00+00:00', count: 0 },
                    { start: '2026-07-06T00:00:00+00:00', count: 0 },
                    { start: '2026-07-13T00:00:00+00:00', count: 0 },
                    { start: '2026-07-20T00:00:00+00:00', count: 0 },
                    { start: '2026-07-27T00:00:00+00:00', count: 0 },
                    { start: '2026-08-03T00:00:00+00:00', count: 0 },
                    { start: '2026-08-10T00:00:00+00:00', count: 0 },
                    { start: '2026-08-17T00:00:00+00:00', count: 0 },
                    { start: '2026-08-24T00:00:00+00:00', count: 0 },
                    { start: '2026-08-31T00:00:00+00:00', count: 0 },
                    { start: '2026-09-07T00:00:00+00:00', count: 0 },
                    { start: '2026-09-14T00:00:00+00:00', count: 0 },
                    { start: '2026-09-21T00:00:00+00:00', count: 0 },
                    { start: '2026-09-28T00:00:00+00:00', count: 0 },
                    { start: '2026-10-05T00:00:00+00:00', count: 0 },
                    { start: '2026-10-12T00:00:00+00:00', count: 4 },
                    { start: '2026-10-19T00:00:00+00:00', count: 10 },
                    { start: '2026-10-26T00:00:00+00:00', count: 11 },
                    { start: '2026-11-02T00:00:00+00:00', count: 10 },
                    { start: '2026-11-09T00:00:00+00:00', count: 11 },
                    { start: '2026-11-16T00:00:00+00:00', count: 10 },
                    { start: '2026-11-23T00:00:00+00:00', count: 3 },
                ],
            },
            outcomes: {
                completed: 30,
                transferred: 7,
                abandoned: 7,
                no_response: 6,
                failed: 5,
                other: 5,
            },
            quality: {
                agent_hangups: 20,
                caller_hangups: 20,
                unknown_hangups: 20,
                median_turns: 3.0,
                median_latency_ms: 200.0,
                median_interruptions: 1.0,
                measured_calls: 44,
            },
            tools: {
                top: [
                    { name: 'google_calendar', count: 24, ok: 12, failed: 12 },
                    { name: 'send_email', count: 24, ok: 24, failed: 0 },
                    { name: 'transfer_call', count: 13, ok: 0, failed: 13 },
                ],
                calls_with_tools: 37,
                excluded: ['hangup_call'],
            },
        };
        const actualDetails = {
            outcome: 'no_response',
            outcome_reason: null,
            duration_s: 72.0,
            ended_by: 'agent',
            turns: null,
            median_latency_ms: null,
            interruptions: 0,
            provider_or_pipeline: 'local',
            timeline: [
                {
                    at_ms: 0,
                    kind: 'stage',
                    label: 'Call reached AVA',
                    status: 'ok',
                    duration_ms: null,
                    tool: null,
                },
                {
                    at_ms: 5000,
                    kind: 'stage',
                    label: 'AVA ended the call',
                    status: 'info',
                    duration_ms: null,
                    tool: null,
                },
                {
                    at_ms: null,
                    kind: 'tool',
                    label: 'google_calendar',
                    status: 'failed',
                    duration_ms: null,
                    tool: {
                        name: 'google_calendar',
                        argument: null,
                        request: {},
                        response: { status: 'error' },
                        error: 'unavailable',
                    },
                },
                {
                    at_ms: null,
                    kind: 'tool',
                    label: 'send_email',
                    status: 'ok',
                    duration_ms: null,
                    tool: {
                        name: 'send_email',
                        argument: '2026-11-28',
                        request: { date: '2026-11-28' },
                        response: { status: 'success' },
                        error: null,
                    },
                },
                {
                    at_ms: null,
                    kind: 'tool',
                    label: 'send_email',
                    status: 'ok',
                    duration_ms: null,
                    tool: {
                        name: 'send_email',
                        argument: '2026-11-28',
                        request: { date: '2026-11-28' },
                        response: { status: 'success' },
                        error: null,
                    },
                },
            ],
            comparison: {
                available: true,
                against: "median of this agent's last 50 completed calls",
                latency_delta_ms: null,
                turns_delta: null,
            },
            recording: {
                available: false,
                url: '/api/calls/bae11a09-95a1-4140-89e6-e6305329b6c8/recording/audio',
                duration_s: null,
            },
            transcript: {
                available: true,
                url: '/api/calls/bae11a09-95a1-4140-89e6-e6305329b6c8/transcript',
            },
        };
        const get = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => {
            if (url === '/api/calls/summary') return { data: actualSummary };
            if (url === '/api/calls/record-1/details') return { data: actualDetails };
            return get(url, config);
        });
        render(
            <MemoryRouter initialEntries={['/history?id=record-1&tab=details']}>
                <CallHistoryPage />
            </MemoryRouter>
        );
        expect(await screen.findByText('AVA ended the call')).toBeVisible();
        expect(screen.getByText('Unavailable')).toBeVisible();
        expect(screen.getByText('No reason recorded')).toBeVisible();
        expect((await screen.findAllByText('google_calendar'))[0]).toBeVisible();
        expect(screen.getByRole('tab', { name: 'Details' })).toHaveAttribute(
            'aria-selected',
            'true'
        );
    });
    it('shows the details overview as figure tiles without help glyphs', async () => {
        render(<MemoryRouter initialEntries={['/history?id=record-1&tab=details']}><CallHistoryPage/></MemoryRouter>);
        const dialog=await screen.findByRole('dialog',{name:/12025550123/});
        const figures=await within(dialog).findByLabelText('Call figures');
        for (const caption of ['Outcome','Duration','Median latency · 2 turns','Max latency','Interruptions (barge-ins)']) expect(within(figures).getByText(caption)).toBeVisible();
        expect(within(figures).getByText('01:19')).toBeVisible();
        expect(within(figures).getByText('0.75 s')).toBeVisible();
        expect(within(dialog).queryAllByRole('button',{name:/ help$/})).toHaveLength(0);
    });
    it.each([
        ['Synthetic provider failure','Recorded fallback reason','Synthetic provider failure'],
        [null,'Recorded fallback reason','Recorded fallback reason'],
        [null,null,'No reason recorded'],
    ])('shows one outcome reason with error precedence (%s)', async (error, reason, expected) => {
        const get=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async(url,config)=>{
            if(url==='/api/calls/record-1') return {data:{...callDetail,error_message:error}};
            if(url==='/api/calls/record-1/details') return {data:{outcome_reason:reason,timeline:[],median_latency_ms:null,comparison:{available:false}}};
            return get(url,config);
        });
        render(<MemoryRouter initialEntries={['/history?id=record-1&tab=details']}><CallHistoryPage/></MemoryRouter>);
        const reasonSection=await screen.findByRole('region',{name:'Call outcome reason'});
        await waitFor(()=>expect(reasonSection).toHaveTextContent(expected));
        expect(screen.getAllByText(expected)).toHaveLength(1);
        expect(screen.queryByRole('heading',{name:/^Error$/})).toBeNull();
    });

    it('matches the mock list: one filter row, plain uppercase table, tinted outcome, two review buttons', async () => {
        const get=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async(url,config)=>{
            if(url==='/api/calls')return {data:{calls:[{...callDetail,has_transcript:true}],total:51,total_pages:3}};
            if(url==='/api/agents')return {data:[{slug:'demo_deepgram',display_name:'Reception'}]};
            if(url==='/api/calls/summary')return {data:summaryFixture};
            return get(url,config);
        });
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        const row=await screen.findByRole('row',{name:/Open call details for 12025550123/});
        const cells=within(row).getAllByRole('cell');
        expect(cells[0]).toHaveTextContent(/^12025550123 · Alice/);
        expect(cells[0].textContent).not.toMatch(/T21:16/);
        await waitFor(()=>expect(cells[1]).toHaveTextContent(/^Reception$/));
        expect(within(row).queryByText('Agent')).toBeNull();
        expect(cells[2]).toHaveTextContent('01:19');
        expect(within(cells[3]).getByText('Completed')).toHaveClass('text-success');
        expect(within(cells[4]).getByRole('button',{name:'Transcript'})).toHaveClass('border');
        expect(within(cells[4]).getByRole('button',{name:'Details'})).toHaveClass('border');
        expect(screen.getAllByRole('columnheader').map(h=>h.textContent)).toEqual(['Caller / time','Agent','Duration','Outcome','Review']);
        expect(screen.getAllByRole('columnheader')[0]).toHaveClass('uppercase');
        const filters=screen.getByLabelText('Call history filters');
        expect(within(filters).getByRole('combobox',{name:'Outcome'})).toHaveDisplayValue('Outcome · All');
        expect(within(filters).getByRole('combobox',{name:'Agent'})).toHaveDisplayValue('Agent · All');
        expect(within(filters).getByRole('button',{name:'More filters ▾'})).toBeVisible();
        expect(screen.queryByRole('button',{name:/help$/})).toBeNull();
        const pages=screen.getByRole('navigation',{name:'Pages'});
        expect(within(pages).getAllByRole('button').map(b=>b.getAttribute('aria-label'))).toEqual(['Previous page','Page 1','Page 2','Page 3','Next page']);
        expect(screen.getByText('Showing 1–20 of 51 recorded calls · all time')).toBeVisible();
    });

    it('fills the cards as the mock: outcome pills filter, tool bars and one header line', async () => {
        const get=vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async(url,config)=>url==='/api/calls/summary'?{data:{...summaryFixture,tools:{top:[{name:'transfer_call',count:6,ok:6,failed:0},{name:'calendar',count:3,ok:3,failed:0}],calls_with_tools:5,excluded:['hangup_call']}}}:get(url,config));
        render(<MemoryRouter><CallHistoryPage/></MemoryRouter>);
        const tools=await screen.findByLabelText('Tool usage');
        expect(await within(tools).findByText('Top 2 tools · hang-up excluded · 9 uses in 5 calls')).toBeVisible();
        const fills=tools.querySelectorAll('[data-share-fill]');
        expect(fills).toHaveLength(2);
        expect(fills[1]).toHaveStyle({width:'50%'});
        const outcomes=screen.getByLabelText('Call outcomes');
        expect(within(outcomes).getByText('Same definitions as the Dashboard · click a pill to filter the list')).toBeVisible();
        expect(within(outcomes).getByRole('button',{name:'1 Abandoned'})).toHaveClass('text-brand-text');
        fireEvent.click(within(outcomes).getByRole('button',{name:'1 No response'}));
        await waitFor(()=>expect(vi.mocked(axios.get).mock.calls.filter(([u])=>u==='/api/calls').slice(-1)[0]?.[1]?.params).toMatchObject({outcome:'no_input_timeout,no_response'}));
        expect(screen.getByRole('heading',{level:1,name:'Call history'})).toBeVisible();
        expect(screen.getByText('12 recorded calls')).toBeVisible();
        expect(screen.getByText('Period: all time · set on the Total calls card')).toBeVisible();
    });

    it('opens on Transcript first with offset turns and hides tool payloads unless privacy is Off', async () => {
        mocks.content=true;
        const get=vi.mocked(axios.get).getMockImplementation()!;
        const timeline=[{at_ms:17000,kind:'tool',label:'Tool',status:'succeeded',duration_ms:1200,tool:{name:'book_appointment',argument:'Tue 09:00',request:{slot:'secret-request'},response:{ok:true},error:null}}];
        let mode='show_routing';
        vi.mocked(axios.get).mockImplementation(async(url,config)=>{
            if(url==='/api/calls/record-1')return {data:{...callDetail,conversation_history:[{role:'assistant',content:'Recorded greeting',at_ms:4000}]}};
            if(url==='/api/calls/record-1/details')return {data:{outcome:'completed',outcome_reason:null,duration_s:79,median_latency_ms:900,turns:2,interruptions:0,timeline,recording:{available:false},transcript:{available:true}}};
            if(url==='/api/calls/redaction-policy'){const r=await get(url,config) as {data:Record<string,unknown>};return {data:{...r.data,configured_mode:mode}};}
            return get(url,config);
        });
        const view=render(<MemoryRouter initialEntries={['/history?id=record-1']}><CallHistoryPage/></MemoryRouter>);
        const tabs=await screen.findAllByRole('tab');
        expect(tabs.map(t=>t.textContent)).toEqual(['Transcript','Details','Timeline']);
        expect(screen.getByRole('tab',{name:'Transcript'})).toHaveAttribute('aria-selected','true');
        expect(screen.getByText('AVA 0:04')).toBeVisible();
        fireEvent.click(screen.getByRole('tab',{name:'Details'}));
        expect(await screen.findByText('book_appointment')).toBeVisible();
        expect(screen.queryByText(/secret-request/)).toBeNull();
        view.unmount();
        mode='off';
        render(<MemoryRouter initialEntries={['/history?id=record-1&tab=details']}><CallHistoryPage/></MemoryRouter>);
        expect(await screen.findByText('▸ show request and result')).toBeInTheDocument();
        expect(screen.getByText(/secret-request/)).toBeInTheDocument();
    });
});
