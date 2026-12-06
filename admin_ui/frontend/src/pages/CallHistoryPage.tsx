import { Field, Select, TextInput } from '@/components/ui';
import { useQuery, useQueryStore } from '../lib/query';
import { Skeleton } from '../components/ui/Skeleton';
import { useAuth } from '../auth/AuthContext';
import { openAskAva } from '../components/assistant/AskAvaDrawer';
import { useState, useEffect, useCallback, useMemo, useRef, startTransition } from 'react';
import {
    AlignLeft,
    ArrowUpRight,
    Phone,
    Loader2,
    ChevronLeft,
    ChevronRight,
    RefreshCw,
    X,
    Search,
    ShieldCheck,
    SlidersHorizontal,
    Copy,
} from 'lucide-react';
import axios from 'axios';
import { toast } from 'sonner';
import { CallComparison, CallStages } from '../components/calls/CallStages';
import ScopedCallLogs from '../components/calls/ScopedCallLogs';
import { CallNotesPanel } from '../components/calls/CallNotesPanel';
import { CallRecordingPlayer } from '../components/calls/CallRecordingPlayer';
import { PageHeader } from '../components/ui/PageHeader';
import { HangupSplit } from '../components/calls/ConversationQualityCard';
import { PeriodChips, type Period } from '../components/ui/PeriodChips';
import { OutcomeBadge, StatusBadge, type OutcomeKey } from '../components/ui/StatusBadge';
import { ShareBar } from '../components/ui/ShareBar';
import { Figure, SummaryCard } from '../components/ui/SummaryCard';
import { useUiPreferences } from '../lib/uiPreferences';
import { TabStrip } from '../components/shell/TabStrip';
import { notify } from '../components/ui/notify';
import { copyTextToClipboard } from '../utils/clipboard';
import { EmptyState } from '../components/ui/EmptyState';
import { formatAgo, formatClockDuration, formatDateHuman, formatWeekRange } from '../utils/formatDate';
import { IconButton } from '../components/ui/IconButton';
import { usePendingAction } from '../hooks/usePendingAction';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { useLocation, useNavigate } from 'react-router-dom';
import {
    InCallToolGroup,
    PhaseToolGroup,
    type InCallToolCall,
    type PhaseToolCall,
} from '../components/calls/ToolExecutionGroups';

interface CallRecordSummary {
    id: string;
    call_id: string;
    caller_number: string | null;
    caller_name: string | null;
    called_number?: string | null;
    start_time: string | null;
    end_time: string | null;
    duration_seconds: number;
    provider_name: string;
    pipeline_name: string | null;
    context_name: string | null;
    routing_method: string | null; // 'ai_agent' | 'ai_context' | 'default' | null
    voice?: string | null; // Resolved session voice (v7.3.0; null = provider default)
    voice_source?: string | null; // 'override' | 'agent' | 'provider-default' | null
    outcome: string;
    error_message: string | null;
    avg_turn_latency_ms: number;
    total_turns: number;
    barge_in_count: number;
    has_transcript?: boolean;
    has_recording?: boolean;
    median_latency_ms?: number | null;
    external_platform?: string | null;
    external_call_id?: string | null;
    external_direction?: string | null;
    external_disposition?: string | null;
}

interface CallRecordDetail extends CallRecordSummary {
    diagnostics_snapshot?: {
        conversation_id?: string;
        caller_channel_id?: string;
        conversation_completion?: {
            requested_next_step?: string;
            next_step?: string;
            result?: string;
            audio_drained?: boolean;
            context?: string;
            extension?: string;
            priority?: number;
        };
    };
    pipeline_components: Record<string, string>;
    conversation_history: Array<{
        role: string;
        content: string;
        timestamp?: number | string;
        at_ms?: number;
    }>;
    transfer_destination: string | null;
    tool_calls: InCallToolCall[];
    pre_call_tool_calls: PhaseToolCall[];
    post_call_tool_calls: PhaseToolCall[];
    max_turn_latency_ms: number;
    caller_audio_format: string;
    codec_alignment_ok: boolean;
    external_metadata?: {
        mapping_id?: string | null;
        mapping_name?: string | null;
        finalized?: boolean;
        requested_disposition?: string | null;
        disposition_label?: string | null;
        session?: Record<string, any>;
        events?: Array<Record<string, any>>;
    };
    call_metadata: Record<string, string>;
    call_metadata_updates: Array<{
        field: string;
        source: string;
        updated_at?: string;
    }>;
}

type HistoryPeriod = 'all' | '24h' | '7d' | '15d' | '30d';
interface HistorySummary {
    period: HistoryPeriod;
    generated_at: string;
    total: {
        count: number;
        buckets: { start: string; count: number }[];
        bucket: 'hour' | 'day' | 'week';
    };
    outcomes: {
        completed: number;
        transferred: number;
        abandoned: number;
        no_response: number;
        failed: number;
        other: number;
    };
    quality: {
        agent_hangups: number;
        caller_hangups: number;
        unknown_hangups: number;
        median_turns: number | null;
        median_latency_ms: number | null;
        median_interruptions: number | null;
        measured_calls: number;
    };
    tools: {
        top: { name: string; count: number; ok: number; failed: number }[];
        calls_with_tools: number;
        excluded: string[];
    };
}
interface HistoryDetails {
    outcome: string;
    outcome_reason: string | null;
    duration_s: number;
    median_latency_ms: number | null;
    turns: number | null;
    interruptions: number;
    timeline: {
        at_ms: number | null;
        kind: string;
        label: string;
        status: string;
        duration_ms?: number | null;
        tool?: {
            name: string;
            argument: string | null;
            request: unknown;
            response: unknown;
            error: unknown;
        } | null;
    }[];
    recording: { available: boolean };
    transcript: { available: boolean };
}

interface FilterOptions {
    providers: string[];
    pipelines: string[];
    contexts: string[];
    outcomes: string[];
}

interface ToolRedactionPolicy {
    configured_mode: 'strict' | 'show_routing' | 'off';
    configured_value_valid: boolean;
    pending_restart: boolean | null;
    modes: Record<string, string>;
}

const REDACTION_MODE_LABELS: Record<string, string> = {
    strict: 'Strict',
    show_routing: 'Show routing',
    off: 'Off',
};

const outcomeLabel = (outcome: string): string => {
    if (outcome === 'no_input_timeout') return 'No input timeout';
    const text = outcome.replace(/_/g, ' ');
    return text.charAt(0).toUpperCase() + text.slice(1);
};

// Stored call outcomes → the shared outcome badge (Dashboard keys); other stored values keep their own label.
const STORED_OUTCOME_KEYS: Record<string, OutcomeKey> = {
    completed: 'completed',
    transferred: 'transferred',
    abandoned: 'abandoned',
    no_input_timeout: 'no_response',
    no_response: 'no_response',
    failed: 'failed',
    error: 'failed',
};
const CallOutcomeBadge = ({ outcome }: { outcome: string }) => {
    const key = STORED_OUTCOME_KEYS[outcome];
    return key ? <OutcomeBadge outcome={key} /> : <StatusBadge tone="neutral">{outcomeLabel(outcome)}</StatusBadge>;
};
// Card pills filter the list on the stored values behind each Dashboard outcome.
const OUTCOME_FILTERS: Record<'abandoned' | 'no_response' | 'failed', string[]> = {
    abandoned: ['abandoned'],
    no_response: ['no_input_timeout', 'no_response'],
    failed: ['failed', 'error'],
};
const KNOWN_OUTCOMES = ['completed', 'transferred', 'abandoned', 'no_input_timeout', 'no_response', 'failed', 'error'];
const HISTORY_PERIOD_KEY = 'history';
const periodText = (period: HistoryPeriod) =>
    period === 'all' ? 'all time' : period === '24h' ? 'last 24 hours' : `last ${period.slice(0, -1)} days`;
const periodTitle = (period: HistoryPeriod) => {
    const text = periodText(period);
    return text.charAt(0).toUpperCase() + text.slice(1);
};
const figure = (n: number | null | undefined) => (n == null ? '—' : n.toLocaleString());
const seconds = (ms: number) => `${(ms / 1000).toFixed(2)} s`;
const plural = (n: number, word: string) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;
const bucketLabel = (start: string, bucket: HistorySummary['total']['bucket']) => {
    if (bucket === 'week') return formatWeekRange(start, undefined, { utc: true });
    if (bucket === 'day') return formatDateHuman(start, { utc: true });
    const date = new Date(start);
    return `${formatDateHuman(start, { utc: true })} ${String(date.getUTCHours()).padStart(2, '0')}:00 UTC`;
};
function busiestNote(summary: HistorySummary | undefined, period: HistoryPeriod, customRange: boolean) {
    const buckets = summary?.total.buckets ?? [];
    const busiest = buckets.reduce<HistorySummary['total']['buckets'][number] | null>((best, item) => (item.count > (best?.count ?? 0) ? item : best), null);
    if (!summary || !busiest) return summary ? 'No recorded calls in this range' : undefined;
    const peak = `busiest ${summary.total.bucket} ${bucketLabel(busiest.start, summary.total.bucket)} · ${plural(busiest.count, 'call')}`;
    const first = buckets.find(item => item.count > 0);
    return period === 'all' && !customRange && first ? `Since first call · ${formatDateHuman(first.start, { utc: true })} · ${peak}` : peak.charAt(0).toUpperCase() + peak.slice(1);
}
function toolSubtitle(tools: HistorySummary['tools']) {
    const uses = tools.top.reduce((sum, tool) => sum + tool.count, 0);
    const excluded = tools.excluded?.includes('hangup_call') ? ' · hang-up excluded' : '';
    return `Top ${tools.top.length} ${tools.top.length === 1 ? 'tool' : 'tools'}${excluded} · ${plural(uses, 'use')} in ${plural(tools.calls_with_tools ?? 0, 'call')}`;
}
const callTime = (value: string | null) => {
    if (!value) return '—';
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return '—';
    return `${date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })} · ${formatDateHuman(date)}`;
};
// Seconds into the call for a transcript turn (recorded offset first, then wall-clock minus call start).
function turnOffset(msg: { timestamp?: number | string; at_ms?: number }, start: string | null): number | null {
    if (msg.at_ms != null && Number.isFinite(msg.at_ms)) return Math.max(0, msg.at_ms / 1000);
    if (msg.timestamp == null) return null;
    const numeric = Number(msg.timestamp);
    const at = Number.isFinite(numeric) ? (numeric < 1e12 ? numeric * 1000 : numeric) : Date.parse(String(msg.timestamp));
    const begin = Date.parse(start || '');
    return Number.isFinite(at) && Number.isFinite(begin) ? Math.max(0, (at - begin) / 1000) : null;
}
const turnClock = (timestamp?: number | string) => {
    if (timestamp == null) return '';
    const numeric = Number(timestamp);
    const date = new Date(Number.isFinite(numeric) ? (numeric < 1e12 ? numeric * 1000 : numeric) : String(timestamp));
    return Number.isFinite(date.getTime()) ? date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '';
};
const reviewButton = 'inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-2 py-1 text-xs hover:bg-muted';
// Numbered pager: first, last, and the pages around the current one; null marks a gap.
function pageItems(page: number, totalPages: number): (number | null)[] {
    const wanted = new Set([1, totalPages, page - 1, page, page + 1].filter(n => n >= 1 && n <= totalPages));
    const sorted = [...wanted].sort((a, b) => a - b);
    return sorted.flatMap((n, i) => (i > 0 && n - sorted[i - 1] > 1 ? [null, n] : [n]));
}

type OutcomeMode = 'include' | 'exclude';

interface CallHistoryFilters {
    caller_number: string;
    caller_name: string;
    provider_name: string;
    pipeline_name: string;
    context_name: string;
    outcomes: string[];
    outcome_mode: OutcomeMode;
    has_tool_calls: '' | 'true' | 'false';
    min_duration: string;
    max_duration: string;
    start_date: string;
    end_date: string;
    call_metadata_key: string;
    call_metadata_value: string;
}

const EMPTY_FILTERS: CallHistoryFilters = {
    caller_number: '',
    caller_name: '',
    provider_name: '',
    pipeline_name: '',
    context_name: '',
    outcomes: [],
    outcome_mode: 'include',
    has_tool_calls: '',
    min_duration: '',
    max_duration: '',
    start_date: '',
    end_date: '',
    call_metadata_key: '',
    call_metadata_value: '',
};

// Dashboard links carry the exact rolling UTC window and stored failure aliases.
export function dashboardHistoryFilters(search: string): CallHistoryFilters {
    const params = new URLSearchParams(search);
    const outcomes = (params.get('outcome') ?? '')
        .split(',')
        .filter(outcome => ['completed', 'transferred', 'no_input_timeout', 'failed', 'error', 'abandoned'].includes(outcome));
    const date = (name: string) => {
        const value = params.get(name) ?? '';
        return value && Number.isFinite(Date.parse(value)) ? value : '';
    };
    return {
        ...EMPTY_FILTERS,
        outcomes,
        start_date: date('start_date'),
        end_date: date('end_date'),
    };
}

const SIMPLE_FILTER_KEYS = [
    'caller_number',
    'caller_name',
    'provider_name',
    'pipeline_name',
    'context_name',
    'has_tool_calls',
    'min_duration',
    'max_duration',
    'start_date',
    'end_date',
] as const;

// Query params shared by the call list, the statistics and the exports so they always agree.
const buildFilterParams = (
    filters: CallHistoryFilters,
    transcriptSearch: string
): Record<string, string> => {
    const params: Record<string, string> = {};
    SIMPLE_FILTER_KEYS.forEach(key => {
        if (filters[key]) params[key] = filters[key];
    });
    if (filters.outcomes.length > 0) {
        params[filters.outcome_mode === 'exclude' ? 'exclude_outcome' : 'outcome'] =
            filters.outcomes.join(',');
    }
    if (filters.call_metadata_key && filters.call_metadata_value) {
        params.call_metadata_key = filters.call_metadata_key;
        params.call_metadata_value = filters.call_metadata_value;
    }
    if (transcriptSearch) params.transcript_search = transcriptSearch;
    return params;
};

const CALL_DETAILS_FOCUSABLE_SELECTOR =
    'a[href], summary, button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

const isSystemPhoneCall = (
    call: Pick<CallRecordSummary, 'context_name' | 'routing_method' | 'provider_name'>
) =>
    !call.context_name &&
    call.routing_method === 'system_phone' &&
    call.provider_name === 'call_ava';

const systemPhoneLabel = 'Call AVA · System call';

// How a call was routed to its agent (engine writes call_records.routing_method).
// Older calls predating the column have method === null and render nothing.
const RoutingBadge = ({ method }: { method: string | null }) => {
    if (!method) return null;
    const meta: Record<string, { label: string; cls: string }> = {
        ai_agent: { label: 'Agent', cls: 'bg-blue-500/15 text-blue-500' },
        ai_context: { label: 'Legacy agent route', cls: 'bg-purple-500/15 text-purple-500' },
        default: { label: 'Default', cls: 'bg-muted text-muted-foreground' },
    };
    const m = meta[method] ?? { label: method, cls: 'bg-muted text-muted-foreground' };
    return <span className={`px-1.5 py-0.5 rounded text-xs font-medium ${m.cls}`}>{m.label}</span>;
};

const CallHistoryPage = () => {
    const { isAdmin, capabilities, user } = useAuth();
    const displayPreferences = useUiPreferences();
    const periodTouched = useRef(false);
    const preferenceApplied = useRef<string | null>(null);
    const canContent = capabilities.includes('calls.content');
    const canConfig = capabilities.includes('config.read');
    const { confirm } = useConfirmDialog();
    const { pendingAction, isPending, runAction } = usePendingAction();
    const location = useLocation();
    const navigate = useNavigate();
    const cache = useQueryStore();
    const [detailError, setError] = useState<string | null>(null);
    const [selectedCallSummary, setSelectedCallSummary] = useState<CallRecordSummary | null>(null);
    const [selectedCall, setSelectedCall] = useState<CallRecordDetail | null>(null);
    const [selectedCallLoading, setSelectedCallLoading] = useState(false);
    const [period, setPeriod] = useState<HistoryPeriod>(() =>
        'all'
    );
    const [customRange,setCustomRange] = useState(()=>Boolean(dashboardHistoryFilters(location.search).start_date || dashboardHistoryFilters(location.search).end_date));
    const [clockNow, setClockNow] = useState(Date.now());
    useEffect(() => {
        const timer = setInterval(() => setClockNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, []);
    const [recordingAvailable, setRecordingAvailable] = useState(false);
    const [recordingSeek, setRecordingSeek] = useState<
        { seconds: number; requestId: number } | undefined
    >();
    const transcriptAvailable =
        canContent && Boolean(selectedCall?.conversation_history?.length || recordingAvailable);
    // Transcript is the first tab whenever the call has one; an explicit Details or Timeline link still wins.
    const requestedTab = new URLSearchParams(location.search).get('tab');
    const activeTab =
        requestedTab === 'timeline'
            ? 'timeline'
            : transcriptAvailable && requestedTab !== 'details'
              ? 'transcript'
              : 'details';
    const detailRequest = useRef<AbortController | null>(null);
    useEffect(() => () => detailRequest.current?.abort(), []);
    const callDetailsDialogRef = useRef<HTMLDivElement>(null);
    const modalCall = selectedCall ?? selectedCallSummary;
    const callDetailsOpen = Boolean(modalCall);

    // Pagination
    const [page, setPage] = useState(1);
    const [pageSize] = useState(20);

    // Filters
    const [filters, setFilters] = useState<CallHistoryFilters>(() =>
        dashboardHistoryFilters(location.search)
    );
    const [showFilters, setShowFilters] = useState(
        () => dashboardHistoryFilters(location.search).outcomes.length > 0
    );
    const incomingFilters = JSON.stringify(dashboardHistoryFilters(location.search));
    useEffect(() => {
        const next = JSON.parse(incomingFilters) as CallHistoryFilters;
        if (next.outcomes.length || next.start_date || next.end_date) {
            setFilters(next);
            setPeriod('all');
            setCustomRange(Boolean(next.start_date || next.end_date));
            if(next.start_date || next.end_date)periodTouched.current=true;
            setShowFilters(true);
            setPage(1);
        }
    }, [incomingFilters]);

    // Transcript search with debounce
    const [transcriptSearchInput, setTranscriptSearchInput] = useState('');
    const [transcriptSearch, setTranscriptSearch] = useState('');
    const transcriptSearchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

    const clearTranscriptSearch = useCallback(() => {
        if (transcriptSearchTimer.current) {
            clearTimeout(transcriptSearchTimer.current);
            transcriptSearchTimer.current = null;
        }
        setTranscriptSearchInput('');
        setTranscriptSearch('');
        setPage(1);
    }, []);

    const handleTranscriptSearchChange = useCallback((value: string) => {
        setTranscriptSearchInput(value);
        if (transcriptSearchTimer.current) clearTimeout(transcriptSearchTimer.current);
        if (value === '') {
            transcriptSearchTimer.current = null;
            setTranscriptSearch('');
            setPage(1);
            return;
        }
        transcriptSearchTimer.current = setTimeout(() => {
            setTranscriptSearch(value);
            setPage(1);
        }, 300);
    }, []);

    useEffect(() => {
        return () => {
            if (transcriptSearchTimer.current) clearTimeout(transcriptSearchTimer.current);
        };
    }, []);

    const filterParams = useMemo(
        () => buildFilterParams(filters, transcriptSearch),
        [filters, transcriptSearch]
    );
    const hasActiveFilters =
        Object.keys(filterParams).length > 0 ||
        filters.call_metadata_key !== '' ||
        filters.call_metadata_value !== '';

    const updateFilters = useCallback((patch: Partial<CallHistoryFilters>) => {
        setFilters(prev => ({ ...prev, ...patch }));
        setPage(1);
    }, []);

    const toggleOutcome = useCallback((outcome: string) => {
        setFilters(prev => ({
            ...prev,
            outcomes: prev.outcomes.includes(outcome)
                ? prev.outcomes.filter(o => o !== outcome)
                : [...prev.outcomes, outcome],
        }));
        setPage(1);
    }, []);

    const filterKey = JSON.stringify(filterParams);
    const list = useQuery(`calls/list/${page}/${pageSize}/${filterKey}`, async () => {
        const params = { page, page_size: pageSize, ...filterParams };
        return (
            await axios.get<{ calls: CallRecordSummary[]; total: number; total_pages: number }>(
                '/api/calls',
                { params }
            )
        ).data;
    });
    const filterOptions = useQuery(
        'calls/filters',
        async () => (await axios.get<FilterOptions>('/api/calls/filters')).data
    ).data;
    const agentNames =
        useQuery(
            'agents/call-labels',
            async () => {
                const response =
                    await axios.get<{ slug: string; display_name: string }[]>('/api/agents');
                return Object.fromEntries(
                    response.data.map(agent => [agent.slug, agent.display_name])
                );
            },
            { enabled: canConfig }
        ).data ?? {};
    const redactionPolicy = useQuery(
        'calls/redaction-policy',
        async () => (await axios.get<ToolRedactionPolicy>('/api/calls/redaction-policy')).data,
        { enabled: isAdmin }
    ).data;
    const showToolPayloads = canContent && redactionPolicy?.configured_mode === 'off';
    const calls = list.data?.calls ?? [];
    const total = list.data?.total ?? 0;
    const totalPages = list.data?.total_pages ?? 1;
    const summaryQuery = useQuery(
        'calls/summary/' + period + '/' + filterKey,
        async () =>
            (
                await axios.get<HistorySummary>('/api/calls/summary', {
                    params: { period, ...filterParams },
                })
            ).data
    );
    const summary = summaryQuery.data;
    const detailsQuery = useQuery(
        'calls/details/' + (modalCall?.id || ''),
        async () =>
            (
                await axios.get<HistoryDetails>(
                    `/api/calls/${encodeURIComponent(modalCall!.id)}/details`
                )
            ).data,
        { enabled: Boolean(modalCall) }
    );
    const callDetails = detailsQuery.data;
    const applyPeriod = useCallback((value: HistoryPeriod) => {
        setPeriod(value);
        setCustomRange(false);
        const end = new Date();
        updateFilters(value === 'all' ? {start_date:'',end_date:''} : {
            start_date:new Date(end.getTime()-(value === '24h' ? 1 : Number(value.slice(0,-1)))*86400000).toISOString(),
            end_date:end.toISOString(),
        });
    },[updateFilters]);
    const choosePeriod = (value: HistoryPeriod) => {
        periodTouched.current=true;
        applyPeriod(value);
        void displayPreferences.save({periods:{[HISTORY_PERIOD_KEY]:value as Period}});
    };
    const editDate = (patch:Pick<Partial<CallHistoryFilters>,'start_date'|'end_date'>) => {
        periodTouched.current=true;
        setPeriod('all'); // Explicit dates own the B6 range; no rolling-period clamp.
        setCustomRange(true);
        updateFilters(patch);
    };
    useEffect(()=>{
        const account=user?.username??'';
        if(displayPreferences.loading || preferenceApplied.current===account)return;
        preferenceApplied.current=account;
        const incoming=dashboardHistoryFilters(location.search);
        if(periodTouched.current || incoming.start_date || incoming.end_date)return;
        const stored=displayPreferences.preferences.periods?.[HISTORY_PERIOD_KEY] ?? displayPreferences.preferences.history?.period;
        if(stored)applyPeriod(stored);
    },[displayPreferences.loading,displayPreferences.preferences.periods,displayPreferences.preferences.history?.period,user?.username,location.search,applyPeriod]);


    const loading = list.loading;
    const serverMessage = (list.error as { response?: { data?: { detail?: unknown } } } | undefined)
        ?.response?.data?.detail;
    const error =
        detailError ??
        (list.error
            ? typeof serverMessage === 'string'
                ? serverMessage
                : 'Failed to load call history'
            : null);
    const fetchCalls = () => {
        setError(null);
        return list.refetch();
    };
    const fetchStats = summaryQuery.refetch;

    const closeCallDetails = useCallback(() => {
        detailRequest.current?.abort();
        // Keep the modal state and Router 7 URL transition in the same update.
        // Clearing only local state first can replay the still-present deep link.
        startTransition(() => {
            setSelectedCall(null);
            setSelectedCallSummary(null);
            setRecordingAvailable(false);
            setRecordingSeek(undefined);

            const params = new URLSearchParams(location.search);
            if (params.has('id')) {
                params.delete('id');
                const search = params.toString();
                navigate(
                    {
                        pathname: location.pathname,
                        search: search ? `?${search}` : '',
                        hash: location.hash,
                    },
                    { replace: true }
                );
            }
        });
    }, [location.hash, location.pathname, location.search, navigate]);

    useEffect(() => {
        if (!callDetailsOpen) return;
        const dialog = callDetailsDialogRef.current;
        if (!dialog) return;

        const previouslyFocused = document.activeElement as HTMLElement | null;
        const previousBodyOverflow = document.body.style.overflow;

        const isTopmostModal = () => {
            const dialogs = Array.from(
                document.querySelectorAll<HTMLElement>('[role="dialog"], [role="alertdialog"]')
            );
            return dialogs[dialogs.length - 1] === dialog;
        };

        const handleKeyDown = (event: KeyboardEvent) => {
            if (!isTopmostModal()) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                if (!isPending()) closeCallDetails();
                return;
            }
            if (event.key !== 'Tab') return;

            const focusable = Array.from(
                dialog.querySelectorAll<HTMLElement>(CALL_DETAILS_FOCUSABLE_SELECTOR)
            );
            if (focusable.length === 0) {
                event.preventDefault();
                dialog.focus();
                return;
            }

            const first = focusable[0];
            const last = focusable[focusable.length - 1];
            const active = document.activeElement;
            if (event.shiftKey) {
                if (active === first || active === dialog || !dialog.contains(active)) {
                    event.preventDefault();
                    last.focus();
                }
            } else if (active === last || active === dialog || !dialog.contains(active)) {
                event.preventDefault();
                first.focus();
            }
        };

        document.addEventListener('keydown', handleKeyDown);
        document.body.style.overflow = 'hidden';
        dialog.focus();

        return () => {
            document.removeEventListener('keydown', handleKeyDown);
            document.body.style.overflow = previousBodyOverflow;
            previouslyFocused?.focus?.();
        };
    }, [callDetailsOpen, closeCallDetails, isPending]);

    // Deep-link support: /history?id=<call_record_id>
    useEffect(() => {
        const id = new URLSearchParams(location.search).get('id');
        if (!id) return;
        if (selectedCall?.id === id || selectedCallSummary?.id === id) return;

        detailRequest.current?.abort();
        const controller = new AbortController();
        detailRequest.current = controller;
        setSelectedCallSummary(null);
        setSelectedCall(null);
        setSelectedCallLoading(true);
        axios
            .get(`/api/calls/${encodeURIComponent(id)}`, { signal: controller.signal })
            .then(res => {
                if (controller.signal.aborted) return;
                const detail: CallRecordDetail = res.data;
                setSelectedCall(detail);
                setSelectedCallSummary({
                    id: detail.id,
                    call_id: detail.call_id,
                    caller_number: detail.caller_number,
                    caller_name: detail.caller_name,
                    start_time: detail.start_time,
                    end_time: detail.end_time,
                    duration_seconds: detail.duration_seconds,
                    provider_name: detail.provider_name,
                    pipeline_name: detail.pipeline_name,
                    context_name: detail.context_name,
                    routing_method: detail.routing_method,
                    voice: detail.voice,
                    voice_source: detail.voice_source,
                    outcome: detail.outcome,
                    error_message: detail.error_message,
                    avg_turn_latency_ms: detail.avg_turn_latency_ms,
                    total_turns: detail.total_turns,
                    barge_in_count: detail.barge_in_count,
                });
            })
            .catch(err => {
                if (controller.signal.aborted) return;
                console.error('Failed to open deep-linked call record:', err);
                setError(err?.response?.data?.detail || 'Failed to open call history record');
            })
            .finally(() => {
                if (!controller.signal.aborted) setSelectedCallLoading(false);
            });
        return () => controller.abort();
    }, [location.search, selectedCall?.id, selectedCallSummary?.id]);

    const handleExport = async (format: 'csv' | 'json') => {
        try {
            const res = await axios.get(`/api/calls/export/${format}`, {
                params: filterParams,
                responseType: 'blob',
            });

            const url = window.URL.createObjectURL(res.data);
            const a = document.createElement('a');
            a.href = url;
            a.download = `call_history.${format}`;
            a.click();
            window.URL.revokeObjectURL(url);
        } catch (err) {
            console.error('Failed to export:', err);
        }
    };

    const handleDelete = (id: string) =>
        runAction(id, async () => {
            const confirmed = await confirm({
                title: 'Delete this call?',
                description:
                    'The record, transcript and recording link are removed. This cannot be undone.',
                confirmText: 'Delete',
                variant: 'destructive',
            });
            if (!confirmed) return;
            try {
                await axios.delete(`/api/calls/${id}`);
                if (selectedCall?.id === id || selectedCallSummary?.id === id) {
                    closeCallDetails();
                }
                cache.invalidate(['calls', 'home']);
                await Promise.all([fetchCalls(), fetchStats()]);
            } catch (err) {
                console.error('Failed to delete:', err);
                toast.error('Failed to delete call record');
            }
        });

    const openCallDetails = async (call: CallRecordSummary, tab?: 'details' | 'transcript') => {
        const params = new URLSearchParams(location.search);
        if (tab) params.set('tab', tab);
        else params.delete('tab');
        navigate(
            { pathname: location.pathname, search: params.toString(), hash: location.hash },
            { replace: true }
        );
        setRecordingAvailable(false);
        setRecordingSeek(undefined);
        if (isPending()) return;
        detailRequest.current?.abort();
        const controller = new AbortController();
        detailRequest.current = controller;
        setSelectedCallSummary(call);
        setSelectedCall(null);
        setSelectedCallLoading(true);
        try {
            const res = await axios.get(`/api/calls/${encodeURIComponent(call.id)}`, {
                signal: controller.signal,
            });
            if (!controller.signal.aborted) setSelectedCall(res.data);
        } catch (err) {
            if (!controller.signal.aborted) console.error('Failed to fetch call details:', err);
        } finally {
            if (!controller.signal.aborted) setSelectedCallLoading(false);
        }
    };

    const openTroubleshoot = (call: CallRecordSummary | CallRecordDetail) => {
        const callId = call.call_id;
        const params = new URLSearchParams();
        params.set('container', 'ai_engine');
        params.set('mode', 'troubleshoot');
        params.set('view', 'overview');
        params.set('call_id', callId);
        navigate(`/logs?${params.toString()}`);
    };

    const clearFilters = () => {
        clearTranscriptSearch();
        setFilters(EMPTY_FILTERS);
        setPeriod('all');
        setCustomRange(false);
        periodTouched.current=true;
        void displayPreferences.save({periods:{[HISTORY_PERIOD_KEY]:'all'}});
        setPage(1);
    };

    return (
        <div className="space-y-6 tabular-nums">
            <PageHeader
                title="Call history"
                readiness={{
                    label: `${(summary?.total.count ?? total).toLocaleString()} recorded calls`,
                    ready: summary ? true : undefined,
                    facts: [summary?.generated_at ? `Last updated ${formatAgo(summary.generated_at, clockNow)}` : 'Last updated unavailable'],
                    action: <>
                        <button type="button" onClick={()=>{fetchCalls();fetchStats();}} className="rounded p-1 hover:bg-muted" aria-label="Refresh" title="Refresh"><RefreshCw className="h-3.5 w-3.5"/></button>
                        <span aria-hidden="true">·</span><span>Full numbers shown to accounts with call-content access</span>
                    </>,
                }}
                actions={<>
                    <span className="text-xs text-muted-foreground tabular-nums">{customRange ? 'Period: custom range · set in More filters' : `Period: ${periodText(period)} · set on the Total calls card`}</span>
                    {isAdmin && (
                        <details className="relative">
                            <summary className="cursor-pointer list-none rounded-lg border px-3 py-2 text-sm hover:bg-muted">
                                Export ▾
                            </summary>
                            <div className="absolute right-0 z-10 mt-1 flex flex-col rounded-lg border bg-card p-1 text-sm shadow-md">
                                <button type="button" className="rounded px-3 py-1.5 text-left hover:bg-muted" onClick={() => handleExport('csv')}>CSV</button>
                                <button type="button" className="rounded px-3 py-1.5 text-left hover:bg-muted" onClick={() => handleExport('json')}>JSON</button>
                            </div>
                        </details>
                    )}
                </>}
            />
            {/* Summary values are supplied by the call summary API; missing measurements stay explicit. */}
            <div aria-label="Call history summary" className="space-y-2">
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
                    <SummaryCard title="Total calls" meta={customRange ? 'Custom range' : periodTitle(period)} footnote={busiestNote(summary, period, customRange)}>
                        <Figure className="mt-3" inline size="lg" value={figure(summary?.total.count)} caption="Recorded" />
                        <div className="mt-3 flex items-center justify-between gap-2">
                            <span className="text-xs text-muted-foreground">Calls per {summary?.total.bucket ?? 'period'}</span>
                            <PeriodChips label="History period" value={(customRange ? null : period) as Period} onChange={value => choosePeriod(value)} />
                        </div>
                        <div className="mt-3 grid h-16 w-full min-w-0 max-w-full auto-cols-fr grid-flow-col items-end gap-px rounded-sm bg-muted/40" role="img"
                            aria-label={summary?.total.buckets.length ? `Recorded calls per ${summary.total.bucket}` : 'No recorded calls in this range'}>
                            {summary?.total.buckets.map(bucket => (
                                <div key={bucket.start} className="relative h-full min-w-0" title={`${bucketLabel(bucket.start, summary.total.bucket)} · ${bucket.count.toLocaleString()} ${bucket.count === 1 ? 'call' : 'calls'}`}>
                                    <div aria-hidden="true" className="absolute inset-x-0 bottom-0 rounded-t-sm bg-brand-text"
                                        style={{ height: bucket.count === 0 ? 0 : `${Math.max(4, (100 * bucket.count) / Math.max(1, ...summary.total.buckets.map(item => item.count)))}%` }} />
                                </div>
                            ))}
                        </div>
                    </SummaryCard>
                    <SummaryCard title="Call outcomes" meta={customRange ? 'Custom range' : periodTitle(period)} footnote="Same definitions as the Dashboard · click a pill to filter the list">
                        <div className="mt-3 grid grid-cols-3 gap-4">
                            <Figure value={figure(summary?.outcomes.completed)} caption="Completed" />
                            <Figure value={figure(summary?.outcomes.transferred)} caption="Transferred" />
                            <Figure value={figure(summary?.total.count)} caption="Total" />
                        </div>
                        {summary && <div className="mt-3 grid grid-cols-2 gap-2">
                            {([['abandoned', summary.outcomes.abandoned], ['no_response', summary.outcomes.no_response], ['failed', summary.outcomes.failed], ['unknown', summary.outcomes.other]] as const).map(([key, count]) => (
                                <OutcomeBadge key={key} outcome={key} count={count ?? 0} onClick={() => updateFilters({
                                    outcomes: key === 'unknown' ? KNOWN_OUTCOMES : OUTCOME_FILTERS[key],
                                    outcome_mode: key === 'unknown' ? 'exclude' : 'include',
                                })} />
                            ))}
                        </div>}
                    </SummaryCard>
                    <SummaryCard title="Conversation quality" meta={customRange ? 'Custom range' : periodTitle(period)} footnote="Interruptions: caller spoke over AVA. Latency: AVA's first reply after the caller stops.">
                        <HangupSplit endedBy={summary?.quality ? { caller: summary.quality.caller_hangups, ava: summary.quality.agent_hangups, unknown: summary.quality.unknown_hangups } : null} />
                        <div className="mt-3 grid grid-cols-3 gap-3">
                            <Figure size="sm" value={summary?.quality?.median_turns ?? '—'} caption="Exchanges (median)" />
                            <Figure size="sm" value={summary?.quality?.median_latency_ms == null ? '—' : seconds(summary.quality.median_latency_ms)} caption="Median latency" />
                            <Figure size="sm" value={summary?.quality?.median_interruptions ?? '—'} caption="Interruptions (barge-ins)" />
                        </div>
                    </SummaryCard>
                    <SummaryCard title="Tool usage" meta={customRange ? 'Custom range' : periodTitle(period)}>
                        {summary && <p className="mt-1 text-xs text-muted-foreground tabular-nums">{toolSubtitle(summary.tools)}</p>}
                        <div className="mt-3 grid gap-2">
                            {summary?.tools.top.map(tool => (
                                <ShareBar key={tool.name} label={tool.name} valueLabel={tool.count.toLocaleString()} value={tool.count} max={summary.tools.top[0]?.count ?? 1} />
                            ))}
                            {summary && summary.tools.top.length === 0 && <p className="text-xs text-muted-foreground">No tools used in this range.</p>}
                        </div>
                        <button type="button" className="mt-auto self-start pt-3 text-left text-xs text-brand-text hover:underline" onClick={() => updateFilters({ has_tool_calls: 'true' })}>
                            Show calls that used tools →
                        </button>
                    </SummaryCard>
                </div>
                {summaryQuery.error != null && (
                    <p role="alert">
                        Could not refresh call summary.{' '}
                        <button onClick={() => summaryQuery.refetch()} className="underline">
                            Retry
                        </button>
                    </p>
                )}
            </div>

            {displayPreferences.error && <p role="status" className="text-sm text-muted-foreground">{displayPreferences.error} <button type="button" className="underline" onClick={displayPreferences.retry}>Retry display preferences</button></p>}
            <section aria-label="Call list" className="min-w-0 rounded-xl border bg-card">
            <div className="flex min-w-0 items-center gap-2 p-3" aria-label="Call history filters">
                {canContent && (
                    <div className="relative min-w-0 flex-1">
                        <Search aria-hidden="true" className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                        <TextInput
                            type="search"
                            value={transcriptSearchInput}
                            onChange={e => handleTranscriptSearchChange(e.target.value)}
                            placeholder="Search transcripts and notes…"
                            aria-label="Search transcripts"
                            className="h-9 py-1.5 pl-9 pr-8"
                        />
                        {transcriptSearchInput && (
                            <button
                                type="button"
                                onClick={clearTranscriptSearch}
                                aria-label="Clear transcript search"
                                title="Clear transcript search"
                                className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                            >
                                <X className="h-4 w-4" />
                            </button>
                        )}
                    </div>
                )}
                {!canContent && <div className="flex-1" />}
                <Select aria-label="Outcome" className="h-9 w-auto py-1.5" value={filters.outcomes.length && (filters.outcome_mode === 'exclude' || filters.outcomes.length > 1) ? '__advanced' : filters.outcomes[0] ?? ''} onChange={event=>updateFilters({outcomes:event.target.value?[event.target.value]:[],outcome_mode:'include'})}>
                    <option value="">Outcome · All</option>
                    {filters.outcomes.length>0 && (filters.outcome_mode==='exclude'||filters.outcomes.length>1) && <option value="__advanced" disabled>{filters.outcome_mode==='exclude'?'Outcome · Hiding selected':'Outcome · Multiple'}</option>}
                    {filterOptions?.outcomes.map(outcome=><option key={outcome} value={outcome}>{outcomeLabel(outcome)}</option>)}
                </Select>
                <Select aria-label="Agent" className="h-9 w-auto py-1.5" value={filters.context_name} onChange={event=>updateFilters({context_name:event.target.value})}>
                    <option value="">Agent · All</option>
                    {filterOptions?.contexts.map(agent=><option key={agent} value={agent}>{agentNames[agent]||agent}</option>)}
                </Select>
                <button
                    type="button"
                    onClick={() => setShowFilters(!showFilters)}
                    className={`h-9 shrink-0 whitespace-nowrap rounded-lg border px-3 text-sm ${showFilters || hasActiveFilters ? 'border-brand-text/40 bg-brand-muted text-brand-text' : 'hover:bg-muted'}`}
                    aria-expanded={showFilters}
                    aria-controls="call-history-more-filters"
                >
                    More filters ▾
                </button>
                {hasActiveFilters && <button type="button" onClick={clearFilters} className="h-9 shrink-0 rounded-lg border px-3 text-sm hover:bg-muted">Clear</button>}
            </div>

            {/* More filters: every advanced control, labels inside the controls as in the mock. */}
            {showFilters && (
                <div id="call-history-more-filters" aria-label="More call history filters" className="space-y-3 border-t px-3 py-3">
                    <div className="flex flex-wrap items-end gap-2">
                        <Select aria-label="Provider" className="h-9 w-auto py-1.5" value={filters.provider_name} onChange={e => updateFilters({ provider_name: e.target.value })}>
                            <option value="">Provider · All</option>
                            {filterOptions?.providers.map(p => <option key={p} value={p}>{p}</option>)}
                        </Select>
                        <Select aria-label="Pipeline" className="h-9 w-auto py-1.5" value={filters.pipeline_name} onChange={e => updateFilters({ pipeline_name: e.target.value })}>
                            <option value="">Pipeline · All</option>
                            {filterOptions?.pipelines.map(p => <option key={p} value={p}>{p}</option>)}
                        </Select>
                        <Select aria-label="Tool usage" className="h-9 w-auto py-1.5" value={filters.has_tool_calls} onChange={e => updateFilters({ has_tool_calls: e.target.value as CallHistoryFilters['has_tool_calls'] })}>
                            <option value="">Tools · All</option>
                            <option value="true">With tool calls</option>
                            <option value="false">Without tool calls</option>
                        </Select>
                        {canContent && <>
                            <TextInput aria-label="Caller number" className="h-9 w-40 py-1.5" value={filters.caller_number} onChange={e => updateFilters({ caller_number: e.target.value })} placeholder="Caller number" />
                            <TextInput aria-label="Caller name" className="h-9 w-40 py-1.5" value={filters.caller_name} onChange={e => updateFilters({ caller_name: e.target.value })} placeholder="Caller name" />
                        </>}
                        <TextInput aria-label="Minimum duration (seconds)" type="number" min={0} className="h-9 w-40 py-1.5" value={filters.min_duration} onChange={e => updateFilters({ min_duration: e.target.value })} placeholder="Duration ≥ seconds" />
                        <TextInput aria-label="Maximum duration (seconds)" type="number" min={0} className="h-9 w-40 py-1.5" value={filters.max_duration} onChange={e => updateFilters({ max_duration: e.target.value })} placeholder="Duration ≤ seconds" />
                    </div>
                    <div className="flex flex-wrap items-end gap-3">
                        <button type="button" aria-pressed={!customRange&&period==='24h'} onClick={()=>choosePeriod('24h')} className="h-9 rounded-lg border px-3 text-sm tabular-nums hover:bg-muted">Last 24h</button>
                        <Field label="From date" className="space-y-1" help="First UTC date included. A Dashboard link retains its exact 24-hour start time until you edit this filter.">
                            <TextInput type="date" className="h-9 py-1.5" value={filters.start_date.slice(0, 10)} onChange={e => editDate({ start_date: e.target.value })} />
                        </Field>
                        <Field label="To date" className="space-y-1" help="Last UTC date included. A Dashboard link retains its exact end time until you edit this filter.">
                            <TextInput type="date" className="h-9 py-1.5" value={filters.end_date.slice(0, 10)} onChange={e => editDate({ end_date: e.target.value })} />
                        </Field>
                        {canContent && <>
                            <Field label="Metadata field" className="space-y-1" help="Shows calls whose saved call details contain this key and value." htmlFor="call-metadata-key">
                                <TextInput id="call-metadata-key" className="h-9 py-1.5 font-mono" value={filters.call_metadata_key} onChange={e => updateFilters({ call_metadata_key: e.target.value })} placeholder="e.g. customer_tier" />
                            </Field>
                            <Field label="Metadata value (exact)" className="space-y-1" help="Shows calls whose saved call details contain this key and value." htmlFor="call-metadata-value"
                                error={(filters.call_metadata_key && !filters.call_metadata_value) || (!filters.call_metadata_key && filters.call_metadata_value) ? 'Enter both fields to apply this filter.' : undefined}>
                                <TextInput id="call-metadata-value" className="h-9 py-1.5" value={filters.call_metadata_value} onChange={e => updateFilters({ call_metadata_value: e.target.value })} placeholder="Exact value" />
                            </Field>
                        </>}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        <span id="outcome-filter-label" className="text-xs text-muted-foreground">Outcomes</span>
                        <div role="group" aria-label="Outcome filter mode" className="flex overflow-hidden rounded-md border text-xs">
                            {(['include', 'exclude'] as const).map(mode => (
                                <button key={mode} type="button" aria-pressed={filters.outcome_mode === mode} onClick={() => updateFilters({ outcome_mode: mode })}
                                    className={`px-2 py-1 ${filters.outcome_mode === mode ? 'bg-brand-muted text-brand-text' : 'hover:bg-muted'}`}>
                                    {mode === 'include' ? 'Only' : 'Hide'}
                                </button>
                            ))}
                        </div>
                        <div role="group" aria-labelledby="outcome-filter-label" className="flex flex-wrap gap-2">
                            {filterOptions?.outcomes.length ? (
                                filterOptions.outcomes.map(o => (
                                    <button key={o} type="button" aria-pressed={filters.outcomes.includes(o)} onClick={() => toggleOutcome(o)}
                                        className={`rounded-md border px-2 py-1 text-xs ${filters.outcomes.includes(o) ? (filters.outcome_mode === 'exclude' ? 'border-danger/40 bg-danger-muted line-through' : 'border-brand-text/40 bg-brand-muted') : 'hover:bg-muted'}`}>
                                        {outcomeLabel(o)}
                                    </button>
                                ))
                            ) : (
                                <span className="text-xs text-muted-foreground">No outcomes recorded yet</span>
                            )}
                        </div>
                        <button type="button" onClick={clearFilters} className="ml-auto rounded-md border px-3 py-1 text-sm hover:bg-muted">Clear</button>
                    </div>
                    <p className="text-xs text-muted-foreground">Date range follows the period chosen on the Total calls card. Manual dates use a custom range.</p>
                </div>
            )}

            {redactionPolicy && (
                <div aria-label="Tool history privacy" className="flex min-w-0 items-center gap-2 border-t px-3 py-2 text-xs">
                    <ShieldCheck aria-hidden="true" className="h-4 w-4 shrink-0 text-info" />
                    <span className="shrink-0 font-medium">
                        Tool history privacy: {REDACTION_MODE_LABELS[redactionPolicy.configured_mode] || redactionPolicy.configured_mode}
                    </span>
                    {redactionPolicy.pending_restart === true && <StatusBadge tone="abandoned">AI Engine restart pending</StatusBadge>}
                    {!redactionPolicy.configured_value_valid && <StatusBadge tone="failed">Invalid setting; strict fallback</StatusBadge>}
                    <span className="min-w-0 truncate text-muted-foreground">
                        {redactionPolicy.modes[redactionPolicy.configured_mode]} Changes affect future tool executions only; historical redactions cannot be reversed.
                    </span>
                    <button type="button" onClick={() => navigate('/env?section=call-history#system')}
                        className="ml-auto inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2 py-1 text-xs hover:bg-muted">
                        <SlidersHorizontal aria-hidden="true" className="h-3.5 w-3.5" />
                        Configure redaction
                    </button>
                </div>
            )}

            {/* Error State */}
            {error && (
                <div className="border-t bg-destructive/10 p-4 text-destructive">
                    {error}{' '}
                    <button type="button" className="underline" onClick={fetchCalls}>
                        Retry
                    </button>
                </div>
            )}

            {/* Loading State */}
            {loading && <div className="border-t p-4"><Skeleton label="Loading call history…" /></div>}

            {/* Empty State */}
            {!loading && !error && calls.length === 0 && (
                <div className="border-t">
                    <EmptyState
                        icon={Phone}
                        title="No calls found"
                        message={
                            hasActiveFilters
                                ? 'No calls match your filters. Try adjusting your search criteria.'
                                : 'Call history will appear here once calls are made.'
                        }
                    />
                </div>
            )}

            {/* Call List */}
            {!loading && calls.length > 0 && (
                <>
                    <div className="overflow-x-auto border-t">
                        <table className="w-full min-w-[860px] border-collapse text-sm">
                            <thead>
                                <tr>
                                    {['Caller / time', 'Agent', 'Duration', 'Outcome', 'Review'].map(header => (
                                        <th key={header} scope="col" className="border-b px-4 py-2 text-left text-xs font-medium uppercase tracking-wide text-muted-foreground">{header}</th>
                                    ))}
                                </tr>
                            </thead>
                            <tbody>
                                {calls.map(call => (
                                    <tr
                                        key={call.id}
                                        className="cursor-pointer border-b last:border-b-0 hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                                        tabIndex={0}
                                        aria-label={`Open call details for ${call.caller_number || call.call_id}`}
                                        onClick={event => {
                                            event.currentTarget.focus();
                                            void openCallDetails(call);
                                        }}
                                        onKeyDown={event => {
                                            if (
                                                event.target !== event.currentTarget ||
                                                (event.key !== 'Enter' && event.key !== ' ')
                                            )
                                                return;
                                            event.preventDefault();
                                            void openCallDetails(call);
                                        }}
                                    >
                                        <td className="px-4 py-3">
                                            <div className="font-medium tabular-nums">
                                                {call.caller_number || 'Unknown'}
                                                {call.caller_name && <span className="font-normal uppercase text-muted-foreground"> · <span>{call.caller_name}</span></span>}
                                            </div>
                                            <div className="text-xs text-muted-foreground tabular-nums">{callTime(call.start_time)}</div>
                                        </td>
                                        <td className="px-4 py-3">
                                            {call.context_name
                                                ? agentNames[call.context_name] || call.context_name
                                                : isSystemPhoneCall(call) ? systemPhoneLabel : '—'}
                                        </td>
                                        <td className="px-4 py-3 tabular-nums">{formatClockDuration(call.duration_seconds)}</td>
                                        <td className="px-4 py-3"><CallOutcomeBadge outcome={call.outcome} /></td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center gap-2">
                                                {canContent && (call.has_transcript || call.has_recording) && (
                                                    <button type="button" className={reviewButton}
                                                        onClick={event => { event.stopPropagation(); void openCallDetails(call, 'transcript'); }}>
                                                        <AlignLeft aria-hidden="true" className="h-3.5 w-3.5" />Transcript
                                                    </button>
                                                )}
                                                <button type="button" className={reviewButton}
                                                    onClick={event => { event.stopPropagation(); void openCallDetails(call, 'details'); }}>
                                                    <ArrowUpRight aria-hidden="true" className="h-3.5 w-3.5" />Details
                                                </button>
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>

                    {/* Pagination */}
                    <div className="flex flex-wrap items-center justify-between gap-3 border-t px-4 py-3 text-xs text-muted-foreground tabular-nums">
                        <span>
                            Showing {((page - 1) * pageSize + 1).toLocaleString()}–{Math.min(page * pageSize, total).toLocaleString()} of {total.toLocaleString()} recorded calls · {customRange ? 'custom range' : periodText(period)}
                        </span>
                        <nav aria-label="Pages" className="flex items-center gap-1">
                            <IconButton icon={ChevronLeft} iconClassName="h-4 w-4" label="Previous page" onClick={() => setPage(p => Math.max(1, p - 1))} disabled={page === 1}
                                className="rounded-md border p-1.5 hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50" />
                            {pageItems(page, totalPages).map((item, index) => item === null
                                ? <span key={`gap-${index}`} aria-hidden="true" className="px-1">…</span>
                                : <button key={item} type="button" aria-current={item === page ? 'page' : undefined} aria-label={`Page ${item}`} onClick={() => setPage(item)}
                                    className={`min-w-7 rounded-md border px-2 py-1 text-xs ${item === page ? 'border-brand-text/40 bg-brand-muted text-brand-text' : 'hover:bg-muted'}`}>{item}</button>)}
                            <IconButton icon={ChevronRight} iconClassName="h-4 w-4" label="Next page" onClick={() => setPage(p => Math.min(totalPages, p + 1))} disabled={page === totalPages}
                                className="rounded-md border p-1.5 hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50" />
                        </nav>
                        <span>Last updated · {summary?.generated_at ? formatAgo(summary.generated_at, clockNow) : 'unavailable'}</span>
                    </div>
                </>
            )}
            </section>

            {/* Call Detail Modal */}
            {modalCall && (
                <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4">
                    <div
                        ref={callDetailsDialogRef}
                        tabIndex={-1}
                        role="dialog"
                        aria-modal="true"
                        aria-labelledby="call-details-title"
                        className="bg-card border rounded-lg w-full max-w-4xl max-h-[90vh] overflow-hidden flex flex-col focus:outline-none"
                    >
                        {/* Modal Header */}
                        <div className="flex items-center justify-between p-4 border-b">
                            <div>
                                <h2 id="call-details-title" className="text-xl font-semibold tabular-nums">
                                    {modalCall.caller_number || 'Unknown caller'}
                                    {modalCall.caller_name && <span className="uppercase"> · {modalCall.caller_name}</span>}
                                </h2>
                                <p className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground tabular-nums">
                                    <span>{modalCall.context_name ? agentNames[modalCall.context_name] || modalCall.context_name : isSystemPhoneCall(modalCall) ? systemPhoneLabel : 'No agent'}</span>
                                    <span aria-hidden="true">·</span><span>{callTime(modalCall.start_time)}</span>
                                    <span aria-hidden="true">·</span><span>{formatClockDuration(modalCall.duration_seconds)}</span>
                                    <span aria-hidden="true">·</span><CallOutcomeBadge outcome={modalCall.outcome} />
                                </p>
                                {modalCall.call_id && (
                                    <p className="mt-1 flex items-center gap-1.5 text-xs text-muted-foreground">
                                        <span>Call ID</span>
                                        <span className="font-mono text-foreground">{modalCall.call_id}</span>
                                        <button
                                            type="button"
                                            aria-label="Copy call ID"
                                            title="Copy call ID"
                                            className="rounded p-0.5 hover:bg-muted"
                                            onClick={() => {
                                                void copyTextToClipboard(modalCall.call_id).then(ok =>
                                                    notify(ok ? 'info' : 'error', ok ? 'Call ID copied' : 'Could not copy the call ID', { record: false }),
                                                );
                                            }}
                                        >
                                            <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                                        </button>
                                    </p>
                                )}
                            </div>
                            <div className="flex items-center gap-2">
                                <button
                                    onClick={() => {
                                        if (!isPending()) closeCallDetails();
                                    }}
                                    disabled={!!pendingAction}
                                    className="p-2 hover:bg-muted rounded-lg disabled:opacity-50 disabled:cursor-not-allowed"
                                    aria-label="Close call details"
                                    title="Close call details"
                                >
                                    <X className="w-5 h-5" />
                                </button>
                            </div>
                        </div>

                        <TabStrip
                            label="Call sections"
                            tabs={
                                transcriptAvailable
                                    ? [
                                          { id: 'transcript', label: 'Transcript' },
                                          { id: 'details', label: 'Details' },
                                          { id: 'timeline', label: 'Timeline' },
                                      ]
                                    : [
                                          { id: 'details', label: 'Details' },
                                          { id: 'timeline', label: 'Timeline' },
                                      ]
                            }
                        />
                        <div hidden={activeTab !== 'transcript'}>
                            {canContent && (
                                <CallRecordingPlayer
                                    key={modalCall.id}
                                    recordId={modalCall.id}
                                    onAvailabilityChange={setRecordingAvailable}
                                    seekTo={recordingSeek}
                                />
                            )}
                        </div>

                        {/* Modal Content */}
                        <div className="flex-1 overflow-y-auto p-4 space-y-6">
                            {detailsQuery.error != null && (
                                <p role="alert">
                                    Could not load the call timeline.{' '}
                                    <button
                                        className="underline"
                                        onClick={() => detailsQuery.refetch()}
                                    >
                                        Retry
                                    </button>
                                </p>
                            )}
                            {selectedCallLoading && (
                                <div className="flex items-center gap-2 text-sm text-muted-foreground">
                                    <RefreshCw className="w-4 h-4 animate-spin" />
                                    Loading full call details…
                                </div>
                            )}
                            <div hidden={activeTab !== 'timeline'}>
                                <div
                                    key={modalCall.call_id}
                                    className="grid items-start gap-4 xl:grid-cols-2"
                                >
                                    <CallStages callId={modalCall.call_id} />
                                    <CallComparison callId={modalCall.call_id} />
                                </div>
                            </div>
                            <div hidden={activeTab !== 'details'} className="space-y-6">
                                {!isAdmin && canContent && (
                                    <ScopedCallLogs
                                        key={modalCall.call_id}
                                        callId={modalCall.call_id}
                                    />
                                )}
                                {selectedCall &&
                                    selectedCall.routing_method !== 'system_phone' &&
                                    canContent &&
                                    user &&
                                    !user.is_recovery && (
                                        <CallNotesPanel
                                            key={selectedCall.id}
                                            recordId={selectedCall.id}
                                        />
                                    )}
                                {/* Overview */}
                                <div aria-label="Call figures" className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
                                    <div className="rounded-lg border p-3">
                                        <CallOutcomeBadge outcome={modalCall.outcome} />
                                        <div className="mt-1 text-xs text-muted-foreground">Outcome</div>
                                    </div>
                                    <Figure className="rounded-lg border p-3" size="sm" value={formatClockDuration(modalCall.duration_seconds)} caption="Duration" />
                                    <Figure className="rounded-lg border p-3" size="sm" value={callDetails?.median_latency_ms == null ? 'Unavailable' : seconds(callDetails.median_latency_ms)} caption={`Median latency · ${plural(modalCall.total_turns, 'turn')}`} />
                                    {selectedCall?.max_turn_latency_ms != null && (
                                        <Figure className="rounded-lg border p-3" size="sm" value={seconds(selectedCall.max_turn_latency_ms)} caption="Max latency" />
                                    )}
                                    <Figure className="rounded-lg border p-3" size="sm" value={modalCall.barge_in_count} caption="Interruptions (barge-ins)" />
                                    {selectedCall && (() => {
                                        const used = [...new Set([...(selectedCall.pre_call_tool_calls || []), ...(selectedCall.tool_calls || []), ...(selectedCall.post_call_tool_calls || [])].map(tool => tool?.name).filter((name): name is string => Boolean(name)))];
                                        return <Figure className="rounded-lg border p-3" size="sm" value={used.length} caption={used.length ? `Tools · ${used.join(', ')}` : 'Tools used'} />;
                                    })()}
                                </div>

                                {(callDetails || modalCall.error_message) && (
                                    <section aria-label="Call outcome reason">
                                        <h3 className="font-semibold">Outcome reason</h3>
                                        <p className="text-sm">
                                            {modalCall.error_message || callDetails?.outcome_reason || 'No reason recorded'}
                                        </p>
                                    </section>
                                )}
                                {callDetails && (
                                    <section aria-label="What happened">
                                        <h3 className="font-semibold mb-2">What happened</h3>
                                        <ol className="divide-y rounded-lg border text-sm">
                                            {callDetails.timeline.map((event, index) => {
                                                const line = <span className="grid grid-cols-[72px_minmax(0,1fr)] gap-3">
                                                    <span className="text-xs text-muted-foreground tabular-nums">{event.at_ms == null ? '—' : `${(event.at_ms / 1000).toFixed(1)} s`}</span>
                                                    <span className="flex min-w-0 flex-wrap items-center gap-1.5">
                                                        <span>{event.tool?.name || event.label}</span>
                                                        {event.tool?.argument && <span className="text-muted-foreground">· {event.tool.argument}</span>}
                                                        <StatusBadge tone={/fail|error/i.test(event.status) ? 'failed' : /ok|succeed|complete|answer/i.test(event.status) ? 'completed' : 'neutral'}>{event.status}</StatusBadge>
                                                        {event.duration_ms != null && <span className="text-xs text-muted-foreground tabular-nums">{seconds(event.duration_ms)}</span>}
                                                        {event.tool && showToolPayloads && <span className="text-xs text-muted-foreground">▸ show request and result</span>}
                                                    </span>
                                                </span>;
                                                // Sent/Returned only with tool-history privacy Off and call-content access.
                                                if (!event.tool || !showToolPayloads) return <li key={index} className="px-3 py-2">{line}</li>;
                                                return <li key={index} className="px-3 py-2"><details>
                                                    <summary className="cursor-pointer list-none">{line}</summary>
                                                    <div className="ml-[84px] mt-2 space-y-1 text-xs">
                                                        <p className="text-muted-foreground">Sent</p>
                                                        <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(event.tool.request, null, 2)}</pre>
                                                        <p className="text-muted-foreground">Returned</p>
                                                        <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(event.tool.response, null, 2)}</pre>
                                                        {event.tool.error != null && <>
                                                            <p className="text-muted-foreground">Error</p>
                                                            <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(event.tool.error, null, 2)}</pre>
                                                        </>}
                                                    </div>
                                                </details></li>;
                                            })}
                                        </ol>
                                    </section>
                                )}
                                {/* Configuration */}
                                <div>
                                    <h3 className="font-semibold mb-2">Configuration</h3>
                                    <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                                        <div>
                                            <span className="text-muted-foreground">Provider:</span>{' '}
                                            <span className="font-medium">
                                                {modalCall.provider_name}
                                            </span>
                                        </div>
                                        <div>
                                            <span className="text-muted-foreground">Pipeline:</span>{' '}
                                            <span className="font-medium">
                                                {modalCall.pipeline_name || '-'}
                                            </span>
                                        </div>
                                        <div>
                                            <span className="text-muted-foreground">Agent:</span>{' '}
                                            <span className="font-medium">
                                                {modalCall.context_name
                                                    ? agentNames[modalCall.context_name] ||
                                                      modalCall.context_name
                                                    : isSystemPhoneCall(modalCall)
                                                      ? systemPhoneLabel
                                                      : '-'}
                                            </span>
                                            {modalCall.context_name &&
                                                agentNames[modalCall.context_name] && (
                                                    <span className="text-xs text-muted-foreground">
                                                        {' '}
                                                        ({modalCall.context_name})
                                                    </span>
                                                )}
                                            {modalCall.routing_method &&
                                                !isSystemPhoneCall(modalCall) && (
                                                    <span className="ml-2">
                                                        <RoutingBadge
                                                            method={modalCall.routing_method}
                                                        />
                                                    </span>
                                                )}
                                        </div>
                                        {(modalCall.voice || modalCall.voice_source) && (
                                            <div>
                                                <span className="text-muted-foreground">
                                                    Voice:
                                                </span>{' '}
                                                <span className="font-medium">
                                                    {modalCall.voice || 'provider default'}
                                                </span>
                                                {modalCall.voice_source && (
                                                    <span className="text-xs text-muted-foreground">
                                                        {' '}
                                                        (
                                                        {modalCall.voice_source ===
                                                        'provider-default'
                                                            ? 'provider default'
                                                            : `from ${modalCall.voice_source}`}
                                                        )
                                                    </span>
                                                )}
                                            </div>
                                        )}
                                        <div>
                                            <span className="text-muted-foreground">Audio:</span>{' '}
                                            <span className="font-medium">
                                                {selectedCall?.caller_audio_format || '-'}
                                            </span>
                                        </div>
                                    </div>
                                </div>

                                {selectedCall?.external_platform && (
                                    <div>
                                        <h3 className="font-semibold mb-2">External dialer</h3>
                                        <div className="rounded-lg border border-border bg-card p-4">
                                            <div className="grid gap-3 text-sm md:grid-cols-3 lg:grid-cols-6">
                                                <div>
                                                    <div className="text-xs text-muted-foreground">
                                                        Platform
                                                    </div>
                                                    <div className="font-medium uppercase">
                                                        {selectedCall.external_platform}
                                                    </div>
                                                </div>
                                                <div>
                                                    <div className="text-xs text-muted-foreground">
                                                        Call ID
                                                    </div>
                                                    <div className="break-all font-mono text-xs">
                                                        {selectedCall.external_call_id || '-'}
                                                    </div>
                                                </div>
                                                <div>
                                                    <div className="text-xs text-muted-foreground">
                                                        Direction
                                                    </div>
                                                    <div className="font-medium capitalize">
                                                        {selectedCall.external_direction || '-'}
                                                    </div>
                                                </div>
                                                <div>
                                                    <div className="text-xs text-muted-foreground">
                                                        Remote Agent
                                                    </div>
                                                    <div className="font-mono">
                                                        {selectedCall.external_metadata?.session
                                                            ?.agent_user || '-'}
                                                    </div>
                                                </div>
                                                <div>
                                                    <div className="text-xs text-muted-foreground">
                                                        Mapping
                                                    </div>
                                                    <div className="font-medium">
                                                        {selectedCall.external_metadata
                                                            ?.mapping_name ||
                                                            selectedCall.external_metadata
                                                                ?.mapping_id ||
                                                            '-'}
                                                    </div>
                                                </div>
                                                <div>
                                                    <div className="text-xs text-muted-foreground">
                                                        Disposition
                                                    </div>
                                                    <div className="font-mono">
                                                        {selectedCall.external_disposition ||
                                                            selectedCall.external_metadata
                                                                ?.requested_disposition ||
                                                            '-'}
                                                    </div>
                                                    {!selectedCall.external_disposition &&
                                                        selectedCall.external_metadata
                                                            ?.requested_disposition && (
                                                            <div className="text-[11px] text-amber-500">
                                                                requested, not confirmed
                                                            </div>
                                                        )}
                                                </div>
                                            </div>
                                            <div className="mt-3 text-xs text-muted-foreground">
                                                Dialer lifecycle:{' '}
                                                {selectedCall.external_metadata?.finalized
                                                    ? 'finalized'
                                                    : 'not confirmed'}{' '}
                                                · API events:{' '}
                                                {selectedCall.external_metadata?.events?.length ||
                                                    0}
                                            </div>
                                            {(selectedCall.external_metadata?.events?.length || 0) >
                                                0 && (
                                                <details className="mt-3 rounded-md border border-border bg-muted/20 p-3">
                                                    <summary className="cursor-pointer text-xs font-medium">
                                                        VICIdial API evidence
                                                    </summary>
                                                    <pre className="mt-3 max-h-64 overflow-auto whitespace-pre-wrap break-all text-xs text-muted-foreground">
                                                        {JSON.stringify(
                                                            selectedCall.external_metadata?.events,
                                                            null,
                                                            2
                                                        )}
                                                    </pre>
                                                </details>
                                            )}
                                        </div>
                                    </div>
                                )}

                                {selectedCall?.diagnostics_snapshot?.conversation_completion
                                    ?.next_step && (
                                    <section
                                        className="rounded-lg border border-border p-4 mb-4"
                                        aria-label="Conversation completion result"
                                    >
                                        <h3 className="font-semibold">Conversation completion</h3>
                                        <p>
                                            Requested:{' '}
                                            {selectedCall.diagnostics_snapshot
                                                .conversation_completion.requested_next_step ||
                                                'default'}{' '}
                                            · Resolved:{' '}
                                            {
                                                selectedCall.diagnostics_snapshot
                                                    .conversation_completion.next_step
                                            }{' '}
                                            · Result:{' '}
                                            {selectedCall.diagnostics_snapshot
                                                .conversation_completion.result || 'pending'}
                                        </p>
                                        <p className="text-xs text-muted-foreground">
                                            Farewell audio drained:{' '}
                                            {selectedCall.diagnostics_snapshot
                                                .conversation_completion.audio_drained
                                                ? 'yes'
                                                : 'not confirmed'}
                                        </p>
                                    </section>
                                )}
                                {selectedCall &&
                                    Object.keys(selectedCall.call_metadata || {}).length > 0 && (
                                        <div>
                                            <h3 className="font-semibold mb-2">Call Metadata</h3>
                                            <div className="rounded-lg border border-border bg-card p-4">
                                                <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
                                                    {Object.entries(selectedCall.call_metadata).map(
                                                        ([key, value]) => {
                                                            const update = (
                                                                selectedCall.call_metadata_updates ||
                                                                []
                                                            )
                                                                .filter(item => item.field === key)
                                                                .slice(-1)[0];
                                                            return (
                                                                <div
                                                                    key={key}
                                                                    className="rounded-md bg-muted/30 p-3"
                                                                >
                                                                    <div className="flex items-center justify-between gap-2">
                                                                        <span className="font-mono text-xs text-muted-foreground">
                                                                            {key}
                                                                        </span>
                                                                        <span
                                                                            className={`rounded px-1.5 py-0.5 text-[11px] ${
                                                                                update
                                                                                    ? 'bg-blue-500/15 text-blue-600 dark:text-blue-400'
                                                                                    : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                                                                            }`}
                                                                        >
                                                                            {update
                                                                                ? 'Updated during call'
                                                                                : 'Pre-call'}
                                                                        </span>
                                                                    </div>
                                                                    <div className="mt-1 break-words text-sm">
                                                                        {String(value)}
                                                                    </div>
                                                                    {update?.updated_at && (
                                                                        <div className="mt-1 text-[11px] text-muted-foreground">
                                                                            {callTime(update.updated_at)}
                                                                        </div>
                                                                    )}
                                                                </div>
                                                            );
                                                        }
                                                    )}
                                                </div>
                                            </div>
                                        </div>
                                    )}
                            </div>
                            {/* Transcript */}
                            {canContent && activeTab === 'transcript' && (
                                <section aria-label="Conversation">
                                    <h3 className="sr-only">Conversation ({selectedCall?.conversation_history.length || 0} messages)</h3>
                                    {!selectedCall ? (
                                        <div className="rounded-lg bg-muted/30 p-4 text-sm text-muted-foreground">
                                            Load the call to view the transcript
                                        </div>
                                    ) : selectedCall.conversation_history.length === 0 ? (
                                        <p className="text-sm text-muted-foreground">No conversation recorded</p>
                                    ) : (
                                        <>
                                            <ol className="max-h-80 divide-y overflow-y-auto rounded-lg border text-sm">
                                                {selectedCall.conversation_history.map((msg, i) => {
                                                    const offset = turnOffset(msg, modalCall.start_time);
                                                    const who = msg.role === 'assistant' ? 'AVA' : msg.role === 'user' ? 'Caller' : msg.role.charAt(0).toUpperCase() + msg.role.slice(1);
                                                    return (
                                                        <li key={i} className="grid grid-cols-[88px_minmax(0,1fr)] gap-3 px-3 py-2">
                                                            <span className={`text-xs tabular-nums ${msg.role === 'assistant' ? 'text-brand-text' : 'text-muted-foreground'}`}>
                                                                {who} {offset == null ? turnClock(msg.timestamp) : formatClockDuration(offset).replace(/^0(?=\d:)/, '')}
                                                            </span>
                                                            <button type="button" className="text-left hover:underline disabled:no-underline"
                                                                disabled={!recordingAvailable || offset == null}
                                                                onClick={() => { if (offset != null) setRecordingSeek({ seconds: offset, requestId: Date.now() }); }}>
                                                                {msg.content}
                                                            </button>
                                                        </li>
                                                    );
                                                })}
                                            </ol>
                                            {recordingAvailable && <p className="mt-2 text-xs text-muted-foreground">Times are offsets into the recording. Click a turn to play from there.</p>}
                                        </>
                                    )}
                                </section>
                            )}
                            <div hidden={activeTab !== 'details'} className="space-y-6">
                                {/* Tool Executions — unified section grouping all phases */}
                                {selectedCall &&
                                    (() => {
                                        const preCall = selectedCall.pre_call_tool_calls || [];
                                        const inCall = selectedCall.tool_calls || [];
                                        const postCall = selectedCall.post_call_tool_calls || [];
                                        const total =
                                            preCall.length + inCall.length + postCall.length;
                                        if (total === 0) return null;
                                        const hasPending =
                                            postCall.some(t => t?.status === 'pending') ||
                                            preCall.some(t => t?.status === 'pending');
                                        return (
                                            <div>
                                                <div className="flex items-center justify-between mb-2">
                                                    <h3 className="font-semibold">
                                                        Tool Executions ({total})
                                                    </h3>
                                                    {hasPending && selectedCall && (
                                                        <button
                                                            type="button"
                                                            onClick={async () => {
                                                                try {
                                                                    const res = await axios.get(
                                                                        `/api/calls/${selectedCall.id}`
                                                                    );
                                                                    setSelectedCall(res.data);
                                                                } catch (err) {
                                                                    console.error(
                                                                        'Failed to refresh call details:',
                                                                        err
                                                                    );
                                                                }
                                                            }}
                                                            className="text-xs px-2 py-1 rounded bg-muted hover:bg-muted/80 text-muted-foreground"
                                                            title="Refresh — some tools are still running"
                                                        >
                                                            Refresh
                                                        </button>
                                                    )}
                                                </div>
                                                <div className="space-y-4">
                                                    {preCall.length > 0 && (
                                                        <PhaseToolGroup
                                                            phase="pre_call"
                                                            entries={preCall}
                                                        />
                                                    )}
                                                    {inCall.length > 0 && (
                                                        <InCallToolGroup entries={inCall as any} />
                                                    )}
                                                    {postCall.length > 0 && (
                                                        <PhaseToolGroup
                                                            phase="post_call"
                                                            entries={postCall}
                                                        />
                                                    )}
                                                </div>
                                            </div>
                                        );
                                    })()}

                            </div>
                        </div>
                        <footer className="flex flex-wrap items-center gap-3 border-t p-4">
                            <button
                                type="button"
                                className="text-sm text-primary hover:underline"
                                onClick={() => openAskAva(modalCall.call_id)}
                            >
                                Explain this call
                            </button>
                            {isAdmin && (
                                <>
                                    <button
                                        onClick={() => openTroubleshoot(modalCall)}
                                        className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-3"
                                        title="Open Logs filtered to this call"
                                    >
                                        Open logs for this call
                                    </button>
                                    <button
                                        type="button"
                                        aria-label="Delete this call"
                                        disabled={!!pendingAction}
                                        aria-busy={pendingAction === modalCall.id}
                                        onClick={() => handleDelete(modalCall.id)}
                                        className="ml-auto inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-destructive disabled:opacity-50 disabled:cursor-not-allowed"
                                    >
                                        {pendingAction === modalCall.id && (
                                            <Loader2 className="h-4 w-4 animate-spin" />
                                        )}
                                        Delete this call…
                                    </button>
                                </>
                            )}
                        </footer>
                    </div>
                </div>
            )}
        </div>
    );
};

export default CallHistoryPage;
