import { Field, Select, TextInput, Toggle } from '@/components/ui';
import { useQuery, useQueryStore } from '../lib/query';
import { Skeleton } from '../components/ui/Skeleton';
import { useAuth } from '../auth/AuthContext';
import { openAskAva } from '../components/assistant/AskAvaDrawer';
import { useState, useEffect, useCallback, useMemo, useRef, startTransition } from 'react';
import {
    Phone,
    Filter,
    Loader2,
    ChevronLeft,
    ChevronRight,
    RefreshCw,
    X,
    AlertCircle,
    CheckCircle,
    ArrowRightLeft,
    PhoneOff,
    Search,
    ShieldCheck,
    SlidersHorizontal,
} from 'lucide-react';
import axios from 'axios';
import { toast } from 'sonner';
import { CallComparison, CallStages } from '../components/calls/CallStages';
import ScopedCallLogs from '../components/calls/ScopedCallLogs';
import { CallNotesPanel } from '../components/calls/CallNotesPanel';
import { CallRecordingPlayer } from '../components/calls/CallRecordingPlayer';
import { PageHeader } from '../components/ui/PageHeader';
import { CardRow } from '../components/shell/CardRow';
import { conversationQualityCard } from '../components/calls/ConversationQualityCard';
import { PeriodChips } from '../components/shell/PeriodChips';
import { useUiPreferences } from '../lib/uiPreferences';
import { TabStrip } from '../components/shell/TabStrip';
import HelpTooltip from '../components/ui/HelpTooltip';
import { EmptyState } from '../components/ui/EmptyState';

import { FullscreenPanel } from '../components/ui/FullscreenPanel';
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

const formatDuration = (seconds: number): string => {
    if (seconds < 60) return `${Math.round(seconds)}s`;
    const mins = Math.floor(seconds / 60);
    const secs = Math.round(seconds % 60);
    if (mins < 60) return `${mins}m ${secs}s`;
    const hrs = Math.floor(mins / 60);
    const remainMins = mins % 60;
    return `${hrs}h ${remainMins}m`;
};

const formatDate = (dateStr: string | null): string => {
    if (!dateStr) return '-';
    const date = new Date(dateStr);
    return date.toLocaleString();
};

const OutcomeIcon = ({ outcome }: { outcome: string }) => {
    switch (outcome) {
        case 'completed':
            return <CheckCircle className="w-4 h-4 text-green-500" />;
        case 'transferred':
            return <ArrowRightLeft className="w-4 h-4 text-blue-500" />;
        case 'error':
            return <AlertCircle className="w-4 h-4 text-red-500" />;
        case 'abandoned':
            return <PhoneOff className="w-4 h-4 text-yellow-500" />;
        case 'no_input_timeout':
            return <PhoneOff className="w-4 h-4 text-amber-500" />;
        default:
            return <Phone className="w-4 h-4 text-muted-foreground" />;
    }
};

const outcomeLabel = (outcome: string): string => {
    if (outcome === 'no_input_timeout') return 'No input timeout';
    return outcome.replace(/_/g, ' ');
};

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
    const activeTab =
        transcriptAvailable && new URLSearchParams(location.search).get('tab') === 'transcript'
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
        setCustomRange(value === '24h');
        const end = new Date();
        updateFilters(value === 'all' ? {start_date:'',end_date:''} : {
            start_date:new Date(end.getTime()-(value === '24h' ? 1 : Number(value.slice(0,-1)))*86400000).toISOString(),
            end_date:end.toISOString(),
        });
    },[updateFilters]);
    const choosePeriod = (value: HistoryPeriod) => {
        periodTouched.current=true;
        applyPeriod(value);
        if(value!=='24h')void displayPreferences.save({history:{period:value}});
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
        const stored=displayPreferences.preferences.history?.period;
        if(stored)applyPeriod(stored);
    },[displayPreferences.loading,displayPreferences.preferences.history?.period,user?.username,location.search,applyPeriod]);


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

    const openCallDetails = async (call: CallRecordSummary, tab = 'details') => {
        const params = new URLSearchParams(location.search);
        params.set('tab', tab);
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
        void displayPreferences.save({history:{period:'all'}});
        setPage(1);
    };

    return (
        <div className="space-y-6 tabular-nums">
            {/* Header */}
            <PageHeader
                title="Call History"
                description={<span className="inline-flex flex-wrap items-center gap-2 tabular-nums">
                    <span>{`${(summary?.total.count ?? total).toLocaleString()} recorded calls · ${customRange ? 'custom range' : period === 'all' ? 'All time' : 'Last ' + period} · ${summary?.generated_at ? 'Last updated ' + Math.max(0, Math.floor((clockNow - Date.parse(summary.generated_at)) / 1000)) + 's ago' : 'Last updated unavailable'}`}</span>
                    <button type="button" onClick={()=>{fetchCalls();fetchStats();}} className="rounded p-1 hover:bg-muted" aria-label="Refresh" title="Refresh"><RefreshCw className="h-4 w-4"/></button>
                    <span>· Full numbers shown to accounts with call-content access</span>
                </span>}
                actions={
                    isAdmin && (
                        <details className="relative">
                            <summary className="cursor-pointer rounded-lg border px-3 py-2 text-sm">
                                Export ▾
                            </summary>
                            <div className="absolute right-0 z-10 flex gap-2 rounded-lg border bg-card p-3">
                                <button onClick={() => handleExport('csv')}>CSV</button>
                                <button onClick={() => handleExport('json')}>JSON</button>
                            </div>
                        </details>
                    )
                }
            />
            {/* Summary values are supplied by the call summary API; missing measurements stay explicit. */}
            <div aria-label="Call history summary">
                    <CardRow
                        cards={[
                            {
                                id: 'total',
                                label: 'Total calls',
                                help: 'Recorded calls matching the period and active filters.',
                                figures: [
                                    {
                                        value: summary?.total.count ?? '—',
                                        caption: 'Recorded calls',
                                        help: 'Calls in the current filtered range.',
                                    },
                                ],
                                action: <PeriodChips<HistoryPeriod|'custom'> label="History period" value={customRange?'custom':period} options={[{value:'all',label:'All'},{value:'7d',label:'7d'},{value:'15d',label:'15d'},{value:'30d',label:'30d'}]} onChange={value=>{if(value!=='custom')choosePeriod(value);}} help="Choose the time range for all four cards and the call list. Remembered for your account; manual dates and Last 24h are in More filters."/>,
                                content: (
                                    <div
                                        className="mt-3 grid h-16 w-full min-w-0 max-w-full auto-cols-fr grid-flow-col items-end gap-px"
                                        aria-label="Recorded call buckets"
                                    >
                                        {summary?.total.buckets.map(bucket => (
                                            <div
                                                key={bucket.start}
                                                className="relative h-full min-w-0"
                                            >
                                                <div
                                                    aria-hidden="true"
                                                    className="absolute inset-x-0 bottom-0 bg-primary/60"
                                                    style={{
                                                        height: `${Math.max(2, (100 * bucket.count) / Math.max(1, ...summary.total.buckets.map(item => item.count)))}%`,
                                                    }}
                                                />
                                                <div className="absolute inset-0 [&>div]:h-full [&>div]:w-full [&>div>button]:h-full [&>div>button]:w-full [&>div>button]:focus-visible:ring-2 [&>div>button]:focus-visible:ring-ring [&>div>button>svg]:sr-only">
                                                    <HelpTooltip
                                                        content={`${bucket.start}: ${bucket.count} calls`}
                                                        ariaLabel={`${bucket.start} bucket help`}
                                                    />
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                ),
                                note: (
                                    <span>
                                        Busiest {summary?.total.bucket || 'period'}:{' '}
                                        {summary?.total.buckets.length
                                            ? [...summary.total.buckets].sort(
                                                  (a, b) => b.count - a.count
                                              )[0].start
                                            : 'Unavailable'}{' '}
                                        <HelpTooltip
                                            content="The hour, day or week with the most recorded calls in this range."
                                            ariaLabel="Busiest period help"
                                        />
                                    </span>
                                ),
                            },
                            {
                                id: 'outcomes',
                                label: 'Call outcomes',
                                help: 'Outcomes of recorded calls in this range.',
                                figures: [
                                    {
                                        value: summary?.outcomes.completed ?? '—',
                                        caption: 'Completed',
                                        help: 'Calls completed normally.',
                                    },
                                    {
                                        value: summary?.outcomes.transferred ?? '—',
                                        caption: 'Transferred',
                                        help: 'Calls handed to another destination.',
                                    },
                                    {
                                        value: summary?.total.count ?? '—',
                                        caption: 'Total',
                                        help: 'All recorded outcomes.',
                                    },
                                ],
                                pills: [
                                    ['Abandoned', 'abandoned', summary?.outcomes.abandoned],
                                    [
                                        'No response',
                                        'no_input_timeout,no_response',
                                        summary?.outcomes.no_response,
                                    ],
                                    ['Failed', 'failed,error', summary?.outcomes.failed],
                                    ['Unknown', 'unknown', summary?.outcomes.other],
                                ].map(([label, outcome, count]) => (
                                    <span key={label} className="inline-flex items-center gap-1">
                                        <button
                                            className="rounded-full border px-2 py-1 text-xs tabular-nums"
                                            onClick={() =>
                                                updateFilters({
                                                    outcomes:
                                                        label === 'Unknown'
                                                            ? [
                                                                  'completed',
                                                                  'transferred',
                                                                  'abandoned',
                                                                  'no_input_timeout',
                                                                  'no_response',
                                                                  'failed',
                                                                  'error',
                                                              ]
                                                            : String(outcome).split(','),
                                                    outcome_mode:
                                                        label === 'Unknown' ? 'exclude' : 'include',
                                                })
                                            }
                                        >
                                            {label}: {count ?? '—'}
                                        </button>
                                        <HelpTooltip
                                            content={`Filter recorded calls: ${label}.`}
                                            ariaLabel={`${label} outcome help`}
                                        />
                                    </span>
                                )),
                            },
                            conversationQualityCard({
                                figures: [
                                    {
                                        value: summary?.quality.median_turns ?? '—',
                                        caption: 'Exchanges (median)',
                                        help: 'Number of AVA replies in the call, counted from reply timings.',
                                    },
                                    {
                                        value:
                                            summary?.quality.median_latency_ms == null
                                                ? '—'
                                                : (
                                                      summary.quality.median_latency_ms / 1000
                                                  ).toFixed(2) + 's',
                                        caption: 'Median latency',
                                        help: "Typical time from the caller stopping to AVA's first reply. Half of replies are faster.",
                                    },
                                    {
                                        value: summary?.quality.median_interruptions ?? '—',
                                        caption: 'Interruptions (barge-ins)',
                                        help: 'Typical times per call the caller spoke over AVA (median).',
                                    },
                                ],
                                endedBy: summary?.quality ? {caller: summary.quality.caller_hangups, ava: summary.quality.agent_hangups, unknown: summary.quality.unknown_hangups} : null,
                                unavailable: summary?.quality ? undefined : 'Hang-up data unavailable',
                                footnote: 'Interruptions count when the caller spoke over AVA.',
                            }),
                            {
                                id: 'tools',
                                label: 'Tool usage',
                                help: 'The three tools used most in this range. Hang-up is left out.',
                                figures: [],
                                content: (
                                    <ul className="mt-3 space-y-2">
                                        {summary?.tools.top.map(tool => (
                                            <li
                                                key={tool.name}
                                                className="flex justify-between text-sm"
                                            >
                                                <span>{tool.name}</span>
                                                <span>
                                                    {tool.count}
                                                    <HelpTooltip
                                                        content={`${tool.count} uses; ${tool.ok} succeeded; ${tool.failed} failed.`}
                                                        ariaLabel={`${tool.name} usage help`}
                                                    />
                                                </span>
                                            </li>
                                        ))}
                                    </ul>
                                ),
                                note: (
                                    <span className="inline-flex items-center gap-1">
                                        <button
                                            className="text-primary hover:underline"
                                            onClick={() =>
                                                updateFilters({ has_tool_calls: 'true' })
                                            }
                                        >
                                            Show calls that used tools →
                                        </button>
                                        <HelpTooltip
                                            content="Filters the list to calls where AVA used at least one tool."
                                            ariaLabel="Tool filter help"
                                        />
                                    </span>
                                ),
                            },
                        ]}
                    />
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
            <div className="flex flex-wrap items-center gap-2" aria-label="Call history filters">
                <div className="flex flex-wrap items-center gap-2">
                    {canContent && (
                        <>
                            <div className="relative">
                                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground" />
                                <HelpTooltip
                                    content="Search recorded transcripts and call notes. Requires call-content access."
                                    ariaLabel="Transcript and notes search help"
                                />
                                <TextInput
                                    type="text"
                                    value={transcriptSearchInput}
                                    onChange={e => handleTranscriptSearchChange(e.target.value)}
                                    placeholder="Search transcripts and notes..."
                                    aria-label="Search transcripts"
                                    className="pl-9 pr-8 w-56 focus:outline-none focus:ring-1 focus:ring-ring"
                                />
                                {transcriptSearchInput && (
                                    <button
                                        onClick={clearTranscriptSearch}
                                        aria-label="Clear transcript search"
                                        title="Clear transcript search"
                                        className="absolute right-2 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                                    >
                                        <X className="w-4 h-4" />
                                    </button>
                                )}
                            </div>
                        </>
                    )}
                    <Field label="Outcome" help="Show only one recorded outcome; More filters retains multiple outcomes and Only/Hide.">
                        <Select aria-label="Outcome" value={filters.outcomes.length && (filters.outcome_mode === 'exclude' || filters.outcomes.length > 1) ? '__advanced' : filters.outcomes[0] ?? ''} onChange={event=>updateFilters({outcomes:event.target.value?[event.target.value]:[],outcome_mode:'include'})}>
                            <option value="">All outcomes</option>
                            {filters.outcomes.length>0 && (filters.outcome_mode==='exclude'||filters.outcomes.length>1) && <option value="__advanced" disabled>{filters.outcome_mode==='exclude'?'Hide selected outcomes':'Multiple outcomes'}</option>}
                            {filterOptions?.outcomes.map(outcome=><option key={outcome} value={outcome}>{outcomeLabel(outcome)}</option>)}
                        </Select>
                    </Field>
                    <Field label="Agent" help="Filter recorded calls by agent.">
                        <Select aria-label="Agent" value={filters.context_name} onChange={event=>updateFilters({context_name:event.target.value})}>
                            <option value="">All agents</option>
                            {filterOptions?.contexts.map(agent=><option key={agent} value={agent}>{agentNames[agent]||agent}</option>)}
                        </Select>
                    </Field>
                    <div className="relative">
                        <button
                            onClick={() => setShowFilters(!showFilters)}
                            className={`p-2 rounded-lg border transition-colors ${showFilters || hasActiveFilters ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'}`}
                            aria-label="Filters"
                            aria-expanded={showFilters}
                            aria-controls="call-history-more-filters"
                            title="Filters"
                        >
                            <Filter className="w-4 h-4" /> More filters ▾
                        </button>
                        {hasActiveFilters && (
                            <span className="absolute -top-1 -right-1 w-3 h-3 bg-red-500 rounded-full" />
                        )}
                    </div>
                </div>
            </div>

            {/* Filters Panel */}
            {showFilters && (
                <div id="call-history-more-filters" aria-label="More call history filters" className="bg-card border rounded-lg p-4">
                    <p className="mb-4 text-xs text-muted-foreground">Date range follows the period chosen on the Total calls card. Manual dates or Last 24h use a custom range.</p>
                    <div className="mb-4 inline-flex items-center gap-2"><button type="button" aria-pressed={customRange&&period==='24h'} onClick={()=>choosePeriod('24h')} className="rounded-md border px-3 py-2 text-sm tabular-nums">Last 24h</button><HelpTooltip content="Use the exact rolling last 24 hours for all four cards and the list. This custom range does not replace your saved main period." ariaLabel="Last 24h help"/></div>

                    <div className="flex items-center justify-between mb-4">
                        <h3 className="font-semibold">Filters</h3>
                        {hasActiveFilters && (
                            <button
                                onClick={clearFilters}
                                className="text-sm text-primary hover:underline"
                            >
                                Clear all
                            </button>
                        )}
                    </div>
                <div className="col-span-2">
                    <div className="flex items-center justify-between gap-2">
                        <span id="outcome-filter-label" className="text-sm text-muted-foreground">
                            Outcome
                        </span>
                        <div
                            role="group"
                            aria-label="Outcome filter mode"
                            className="flex overflow-hidden rounded-md border text-xs"
                        >
                            {(['include', 'exclude'] as const).map(mode => (
                                <span key={mode} className="inline-flex items-center">
                                    <button
                                        type="button"
                                        aria-pressed={filters.outcome_mode === mode}
                                        onClick={() => updateFilters({ outcome_mode: mode })}
                                        className={`px-2 py-0.5 ${filters.outcome_mode === mode ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'}`}
                                        title={
                                            mode === 'include'
                                                ? 'Show only the selected outcomes'
                                                : 'Hide the selected outcomes'
                                        }
                                    >
                                        {mode === 'include' ? 'Only' : 'Hide'}
                                    </button>
                                    <HelpTooltip
                                        content={
                                            mode === 'include'
                                                ? 'Show only the selected outcomes.'
                                                : 'Hide the selected outcomes.'
                                        }
                                        ariaLabel={`${mode} outcome help`}
                                    />
                                </span>
                            ))}
                        </div>
                    </div>
                    <div
                        role="group"
                        aria-labelledby="outcome-filter-label"
                        className="mt-1 flex flex-wrap gap-2"
                    >
                        {filterOptions?.outcomes.length ? (
                            filterOptions.outcomes.map(o => (
                                <label
                                    key={o}
                                    className={`flex cursor-pointer items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs capitalize ${filters.outcomes.includes(o) ? (filters.outcome_mode === 'exclude' ? 'border-red-500/50 bg-red-500/10 line-through' : 'border-primary bg-primary/10') : 'hover:bg-muted'}`}
                                >
                                    <Toggle
                                        role="checkbox"
                                        className="sr-only"
                                        checked={filters.outcomes.includes(o)}
                                        onChange={() => toggleOutcome(o)}
                                    />
                                    <OutcomeIcon outcome={o} />
                                    {outcomeLabel(o)}
                                    <HelpTooltip
                                        content={`Select ${outcomeLabel(o)} calls for the outcome filter.`}
                                        ariaLabel={`${outcomeLabel(o)} filter help`}
                                    />
                                </label>
                            ))
                        ) : (
                            <span className="text-xs text-muted-foreground">
                                No outcomes recorded yet
                            </span>
                        )}
                    </div>
                </div>
                <button onClick={clearFilters} className="mt-4 rounded-md border px-3 py-2 text-sm">Clear</button>
                    <div className="mt-4 grid grid-cols-2 md:grid-cols-4 lg:grid-cols-5 gap-4">
                        {canContent && (
                            <>
                                <div>
                                    <Field
                                        label="Caller Number"
                                        help="Filter recorded calls by caller number."
                                    >
                                        <TextInput
                                            type="text"
                                            value={filters.caller_number}
                                            onChange={e =>
                                                updateFilters({ caller_number: e.target.value })
                                            }
                                            placeholder="Phone number"
                                            className="mt-1"
                                        />
                                    </Field>
                                </div>
                                <div>
                                    <Field
                                        label="Caller Name"
                                        help="Filter recorded calls by caller name."
                                    >
                                        <TextInput
                                            type="text"
                                            value={filters.caller_name}
                                            onChange={e =>
                                                updateFilters({ caller_name: e.target.value })
                                            }
                                            placeholder="Name"
                                            className="mt-1"
                                        />
                                    </Field>
                                </div>
                            </>
                        )}
                        <div>
                            <Field label="Provider" help="Filter recorded calls by provider.">
                                <Select
                                    value={filters.provider_name}
                                    onChange={e => updateFilters({ provider_name: e.target.value })}
                                    className="mt-1"
                                >
                                    <option value="">All</option>
                                    {filterOptions?.providers.map(p => (
                                        <option key={p} value={p}>
                                            {p}
                                        </option>
                                    ))}
                                </Select>
                            </Field>
                        </div>
                        <div>
                            <Field label="Pipeline" help="Filter recorded calls by pipeline.">
                                <Select
                                    value={filters.pipeline_name}
                                    onChange={e => updateFilters({ pipeline_name: e.target.value })}
                                    className="mt-1"
                                >
                                    <option value="">All</option>
                                    {filterOptions?.pipelines.map(p => (
                                        <option key={p} value={p}>
                                            {p}
                                        </option>
                                    ))}
                                </Select>
                            </Field>
                        </div>
                        <div>
                            <Field
                                label="Tool Usage"
                                help="Filter recorded calls by tool usage."
                                htmlFor="call-tool-usage"
                            >
                                <Select
                                    id="call-tool-usage"
                                    value={filters.has_tool_calls}
                                    onChange={e =>
                                        updateFilters({
                                            has_tool_calls: e.target
                                                .value as CallHistoryFilters['has_tool_calls'],
                                        })
                                    }
                                    className="mt-1"
                                >
                                    <option value="">All</option>
                                    <option value="true">With tool calls</option>
                                    <option value="false">Without tool calls</option>
                                </Select>
                            </Field>
                        </div>
                        <div>
                            <Field
                                label="Min Duration (s)"
                                help="Filter recorded calls by min duration (s)."
                                htmlFor="call-min-duration"
                            >
                                <TextInput
                                    id="call-min-duration"
                                    type="number"
                                    min={0}
                                    value={filters.min_duration}
                                    onChange={e => updateFilters({ min_duration: e.target.value })}
                                    placeholder="0"
                                    className="mt-1"
                                />
                            </Field>
                        </div>
                        <div>
                            <Field
                                label="Max Duration (s)"
                                help="Filter recorded calls by max duration (s)."
                                htmlFor="call-max-duration"
                            >
                                <TextInput
                                    id="call-max-duration"
                                    type="number"
                                    min={0}
                                    value={filters.max_duration}
                                    onChange={e => updateFilters({ max_duration: e.target.value })}
                                    placeholder="Any"
                                    className="mt-1"
                                />
                            </Field>
                        </div>
                        <div>
                            <Field
                                label="From Date"
                                help="First UTC date included. A Dashboard link retains its exact 24-hour start time until you edit this filter."
                            >
                                <TextInput
                                    type="date"
                                    value={filters.start_date.slice(0, 10)}
                                    onChange={e => editDate({ start_date: e.target.value })}
                                    className="mt-1"
                                />
                            </Field>
                        </div>
                        <div>
                            <Field
                                label="To Date"
                                help="Last UTC date included. A Dashboard link retains its exact end time until you edit this filter."
                            >
                                <TextInput
                                    type="date"
                                    value={filters.end_date.slice(0, 10)}
                                    onChange={e => editDate({ end_date: e.target.value })}
                                    className="mt-1"
                                />
                            </Field>
                        </div>
                        {canContent && (
                            <>
                                <div>
                                    <Field
                                        label="Metadata Field"
                                        help="Shows calls whose saved call details contain this key and value."
                                        htmlFor="call-metadata-key"
                                    >
                                        <TextInput
                                            id="call-metadata-key"
                                            type="text"
                                            value={filters.call_metadata_key}
                                            onChange={e =>
                                                updateFilters({ call_metadata_key: e.target.value })
                                            }
                                            placeholder="e.g. customer_tier"
                                            className="mt-1 font-mono"
                                        />
                                    </Field>
                                </div>
                                <div>
                                    <Field
                                        label="Metadata Value (exact)"
                                        help="Shows calls whose saved call details contain this key and value."
                                        htmlFor="call-metadata-value"
                                    >
                                        <TextInput
                                            id="call-metadata-value"
                                            type="text"
                                            value={filters.call_metadata_value}
                                            onChange={e =>
                                                updateFilters({
                                                    call_metadata_value: e.target.value,
                                                })
                                            }
                                            placeholder="Exact value"
                                            className="mt-1"
                                        />
                                    </Field>
                                    {(filters.call_metadata_key && !filters.call_metadata_value) ||
                                    (!filters.call_metadata_key && filters.call_metadata_value) ? (
                                        <div className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                                            Enter both fields to apply this filter.
                                        </div>
                                    ) : null}
                                </div>
                            </>
                        )}
                    </div>
                </div>
            )}

            {redactionPolicy && (
                <div aria-label="Tool history privacy" className="flex flex-wrap items-center justify-between gap-4 rounded-lg border bg-muted/20 px-4 py-3">
                    <div className="flex flex-1 flex-wrap items-center gap-2">
                        <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-blue-500" />
                        <div className="flex flex-1 flex-wrap items-center gap-2">
                            <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                                <span>
                                    Tool history privacy:{' '}
                                    {REDACTION_MODE_LABELS[redactionPolicy.configured_mode] ||
                                        redactionPolicy.configured_mode}
                                </span>
                                {redactionPolicy.pending_restart === true && (
                                    <span className="rounded bg-amber-500/15 px-2 py-0.5 text-xs text-amber-600 dark:text-amber-400">
                                        AI Engine restart pending
                                    </span>
                                )}
                                {!redactionPolicy.configured_value_valid && (
                                    <span className="rounded bg-red-500/15 px-2 py-0.5 text-xs text-red-600 dark:text-red-400">
                                        Invalid setting; strict fallback
                                    </span>
                                )}
                            </div>
                            <p className="text-xs text-muted-foreground">
                                {redactionPolicy.modes[redactionPolicy.configured_mode]} Changes
                                affect future tool executions only; historical redactions cannot be
                                reversed.
                            </p>
                        </div>
                    </div>
                    <button
                        type="button"
                        onClick={() => navigate('/env?section=call-history#system')}
                        className="inline-flex shrink-0 items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm hover:bg-muted"
                    >
                        <SlidersHorizontal className="h-4 w-4" />
                        Configure redaction
                    </button>
                </div>
            )}



            {/* Error State */}
            {error && (
                <div className="bg-destructive/10 border border-destructive/20 rounded-lg p-4 text-destructive">
                    {error}{' '}
                    <button type="button" className="underline" onClick={fetchCalls}>
                        Retry
                    </button>
                </div>
            )}

            {/* Loading State */}
            {loading && <Skeleton label="Loading call history…" />}

            {/* Empty State */}
            {!loading && !error && calls.length === 0 && (
                <EmptyState
                    icon={Phone}
                    title="No Calls Found"
                    message={
                        hasActiveFilters
                            ? 'No calls match your filters. Try adjusting your search criteria.'
                            : 'Call history will appear here once calls are made.'
                    }
                />
            )}

            {/* Call List */}
            {!loading && calls.length > 0 && (
                <FullscreenPanel title="Call History">
                    <div className="bg-card border rounded-lg overflow-x-auto">
                        <table className="w-full min-w-[1000px]">
                            <thead className="bg-muted/50">
                                <tr>
                                    <th className="text-left px-4 py-3 text-sm font-medium">
                                        Caller / time
                                    </th>
                                    <th className="text-left px-4 py-3 text-sm font-medium">
                                        Agent
                                    </th>
                                    <th className="text-left px-4 py-3 text-sm font-medium">
                                        Duration
                                    </th>
                                    <th className="text-left px-4 py-3 text-sm font-medium">
                                        Outcome
                                    </th>
                                    <th className="text-left px-4 py-3 text-sm font-medium">
                                        Review
                                    </th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border">
                                {calls.map(call => (
                                    <tr
                                        key={call.id}
                                        className="hover:bg-muted/30 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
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
                                            <div className="font-medium">
                                                {call.caller_number || 'Unknown'}
                                            </div>
                                            {call.caller_name && (
                                                <div className="text-sm text-muted-foreground">
                                                    {call.caller_name}
                                                </div>
                                            )}
                                            <div className="text-xs text-muted-foreground">
                                                {formatDate(call.start_time)}
                                            </div>
                                        </td>
                                        <td className="px-4 py-3">
                                            {call.context_name ? (
                                                <div className="flex flex-col gap-1">
                                                    <span className="text-sm font-medium">
                                                        {agentNames[call.context_name] ||
                                                            call.context_name}
                                                    </span>
                                                    <div className="flex items-center gap-2">
                                                        {agentNames[call.context_name] && (
                                                            <span className="text-xs text-muted-foreground">
                                                                {call.context_name}
                                                            </span>
                                                        )}
                                                        <RoutingBadge
                                                            method={call.routing_method}
                                                        />
                                                    </div>
                                                </div>
                                            ) : (
                                                <span className="text-sm">
                                                    {isSystemPhoneCall(call)
                                                        ? systemPhoneLabel
                                                        : '-'}
                                                </span>
                                            )}
                                        </td>
                                        <td className="px-4 py-3 text-sm tabular-nums">
                                            {formatDuration(call.duration_seconds)}
                                        </td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center gap-2">
                                                <OutcomeIcon outcome={call.outcome} />
                                                <span className="text-sm capitalize">
                                                    {outcomeLabel(call.outcome)}
                                                </span>
                                            </div>
                                        </td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center gap-2">
                                                {canContent &&
                                                    (call.has_transcript || call.has_recording) && (
                                                        <button
                                                            type="button"
                                                            onClick={event => {
                                                                event.stopPropagation();
                                                                void openCallDetails(
                                                                    call,
                                                                    'transcript'
                                                                );
                                                            }}
                                                            className="text-sm text-primary hover:underline"
                                                        >
                                                            Transcript
                                                        </button>
                                                    )}
                                                <button
                                                    type="button"
                                                    onClick={event => {
                                                        event.stopPropagation();
                                                        void openCallDetails(call);
                                                    }}
                                                    className="text-sm text-primary hover:underline"
                                                >
                                                    Details
                                                </button>
                                                <HelpTooltip
                                                    content="Transcript shows what was said; Details shows what happened and why."
                                                    ariaLabel="Review help"
                                                />
                                            </div>
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>

                    {/* Pagination */}
                    <div className="flex items-center justify-between">
                        <div className="text-sm text-muted-foreground tabular-nums">
                            Showing {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)}{' '}
                            of {total}
                        </div>
                        <div className="flex items-center gap-2">
                            <IconButton
                                icon={ChevronLeft}
                                iconClassName="w-5 h-5"
                                label="Previous page"
                                onClick={() => setPage(p => Math.max(1, p - 1))}
                                disabled={page === 1}
                                className="p-2 rounded-lg border hover:bg-muted disabled:opacity-50 disabled:cursor-not-allowed"
                            />
                            <span className="text-sm tabular-nums">
                                Page {page} of {totalPages}
                            </span>
                            <IconButton
                                icon={ChevronRight}
                                iconClassName="w-5 h-5"
                                label="Next page"
                                onClick={() => setPage(p => Math.min(totalPages, p + 1))}
                                disabled={page === totalPages}
                                className="p-2 rounded-lg border hover:bg-muted disabled:opacity-50 disabled:cursor-not-allowed"
                            />
                        </div>
                    </div>
                </FullscreenPanel>
            )}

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
                                <h2 id="call-details-title" className="text-xl font-semibold">
                                    Call Details
                                </h2>
                                <p className="text-sm text-muted-foreground">{modalCall.call_id}</p>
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
                                          { id: 'details', label: 'Details' },
                                          { id: 'transcript', label: 'Transcript' },
                                      ]
                                    : [{ id: 'details', label: 'Details' }]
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
                            <div hidden={activeTab !== 'details'} className="space-y-6">
                                {!isAdmin && canContent && (
                                    <ScopedCallLogs
                                        key={modalCall.call_id}
                                        callId={modalCall.call_id}
                                    />
                                )}
                                <div
                                    key={modalCall.call_id}
                                    className="grid items-start gap-4 xl:grid-cols-2"
                                >
                                    <CallStages callId={modalCall.call_id} />
                                    <CallComparison callId={modalCall.call_id} />
                                </div>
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
                                <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
                                    <div>
                                        <div className="text-sm text-muted-foreground">Caller</div>
                                        <div className="font-medium">
                                            {modalCall.caller_number || 'Unknown'}
                                        </div>
                                        {modalCall.caller_name && (
                                            <div className="text-sm">{modalCall.caller_name}</div>
                                        )}
                                    </div>
                                    <div>
                                        <div className="text-sm text-muted-foreground">
                                            Duration <HelpTooltip content="Recorded length of this call." ariaLabel="Call duration help" />
                                        </div>
                                        <div className="font-medium">
                                            {formatDuration(modalCall.duration_seconds)}
                                        </div>
                                    </div>
                                    <div>
                                        <div className="text-sm text-muted-foreground">Outcome <HelpTooltip content="Recorded result of this call." ariaLabel="Call outcome help" /></div>
                                        <div className="flex items-center gap-2">
                                            <OutcomeIcon outcome={modalCall.outcome} />
                                            <span className="font-medium capitalize">
                                                {outcomeLabel(modalCall.outcome)}
                                            </span>
                                        </div>
                                    </div>
                                    <div>
                                        <div className="text-sm text-muted-foreground">Turns <HelpTooltip content="Number of AVA replies recorded for this call." ariaLabel="Call turns help" /></div>
                                        <div className="font-medium">{modalCall.total_turns}</div>
                                    </div>
                                    <div>
                                        <div className="text-sm text-muted-foreground">
                                            Median latency{' '}
                                            <HelpTooltip
                                                content="Typical time from the caller stopping to AVA's first reply. Half of replies are faster."
                                                ariaLabel="Call median latency help"
                                            />
                                        </div>
                                        <div className="font-medium">
                                            {callDetails?.median_latency_ms == null
                                                ? 'Unavailable'
                                                : (callDetails.median_latency_ms / 1000).toFixed(
                                                      2
                                                  ) + 's'}
                                        </div>
                                    </div>
                                    {selectedCall?.max_turn_latency_ms != null && (
                                        <div>
                                            <div className="text-sm text-muted-foreground">
                                                Max Latency <HelpTooltip content="Longest recorded turn response time in this call." ariaLabel="Call maximum latency help" />
                                            </div>
                                            <div className="font-medium">
                                                {(selectedCall.max_turn_latency_ms / 1000).toFixed(
                                                    2
                                                )}
                                                s
                                            </div>
                                        </div>
                                    )}
                                    <div>
                                        <div className="text-sm text-muted-foreground">
                                            Barge-ins <HelpTooltip content="Times the caller spoke over AVA during this call." ariaLabel="Call barge-ins help" />
                                        </div>
                                        <div className="font-medium">
                                            {modalCall.barge_in_count}
                                        </div>
                                    </div>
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
                                        <div className="space-y-2">
                                            {callDetails.timeline.map((event, index) => (
                                                <details
                                                    key={index}
                                                    className="rounded-lg border p-3"
                                                >
                                                    <summary className="cursor-pointer text-sm">
                                                        {event.tool?.name || event.label}{' '}
                                                        {event.tool?.argument}{' '}
                                                        <span className="rounded bg-muted px-2 py-0.5 text-xs">
                                                            {event.status}
                                                        </span>{' '}
                                                        {event.duration_ms != null &&
                                                            `${event.duration_ms}ms`}
                                                        <HelpTooltip
                                                            content="A tool AVA used. Expand it to see what was sent and what came back."
                                                            ariaLabel={`${event.label} timeline help`}
                                                        />
                                                    </summary>
                                                    {event.tool && (
                                                        <div className="mt-2 space-y-2 text-xs">
                                                            <p>Sent</p>
                                                            <pre className="overflow-auto whitespace-pre-wrap">
                                                                {JSON.stringify(
                                                                    event.tool.request,
                                                                    null,
                                                                    2
                                                                )}
                                                            </pre>
                                                            <p>Returned</p>
                                                            <pre className="overflow-auto whitespace-pre-wrap">
                                                                {JSON.stringify(
                                                                    event.tool.response,
                                                                    null,
                                                                    2
                                                                )}
                                                            </pre>
                                                            {event.tool.error != null && (
                                                                <>
                                                                    <p>Error</p>
                                                                    <pre className="overflow-auto whitespace-pre-wrap">
                                                                        {JSON.stringify(
                                                                            event.tool.error,
                                                                            null,
                                                                            2
                                                                        )}
                                                                    </pre>
                                                                </>
                                                            )}
                                                        </div>
                                                    )}
                                                </details>
                                            ))}
                                        </div>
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
                                                                            {formatDate(
                                                                                update.updated_at
                                                                            )}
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
                                <>
                                    <div>
                                        <h3 className="font-semibold mb-2">
                                            Conversation (
                                            {selectedCall?.conversation_history.length || 0}{' '}
                                            messages)
                                        </h3>
                                        {!selectedCall ? (
                                            <div className="bg-muted/30 rounded-lg p-4 text-sm text-muted-foreground">
                                                Load the call to view the transcript
                                            </div>
                                        ) : (
                                            <div className="bg-muted/30 rounded-lg p-4 max-h-64 overflow-y-auto space-y-3">
                                                {selectedCall.conversation_history.length === 0 ? (
                                                    <p className="text-muted-foreground text-sm">
                                                        No conversation recorded
                                                    </p>
                                                ) : (
                                                    selectedCall.conversation_history.map(
                                                        (msg, i) => (
                                                            <div
                                                                key={i}
                                                                className={`flex ${msg.role === 'assistant' ? 'justify-start' : 'justify-end'}`}
                                                            >
                                                                <div
                                                                    className={`max-w-[80%] rounded-lg px-3 py-2 ${
                                                                        msg.role === 'assistant'
                                                                            ? 'bg-primary/10 text-foreground'
                                                                            : 'bg-muted text-foreground'
                                                                    }`}
                                                                >
                                                                    <div className="text-xs text-muted-foreground mb-1 capitalize">
                                                                        {msg.role}
                                                                    </div>
                                                                    <button
                                                                        type="button"
                                                                        className="text-left text-sm hover:underline"
                                                                        disabled={
                                                                            !recordingAvailable ||
                                                                            (msg.timestamp ==
                                                                                null &&
                                                                                msg.at_ms == null)
                                                                        }
                                                                        onClick={() => {
                                                                            if (
                                                                                msg.at_ms != null &&
                                                                                Number.isFinite(
                                                                                    msg.at_ms
                                                                                )
                                                                            ) {
                                                                                setRecordingSeek({
                                                                                    seconds:
                                                                                        Math.max(
                                                                                            0,
                                                                                            msg.at_ms /
                                                                                                1000
                                                                                        ),
                                                                                    requestId:
                                                                                        Date.now(),
                                                                                });
                                                                                return;
                                                                            }
                                                                            const raw =
                                                                                msg.timestamp!;
                                                                            const numeric =
                                                                                Number(raw);
                                                                            const at =
                                                                                Number.isFinite(
                                                                                    numeric
                                                                                )
                                                                                    ? numeric < 1e12
                                                                                        ? numeric *
                                                                                          1000
                                                                                        : numeric
                                                                                    : Date.parse(
                                                                                          String(
                                                                                              raw
                                                                                          )
                                                                                      );
                                                                            const start =
                                                                                Date.parse(
                                                                                    modalCall.start_time ||
                                                                                        ''
                                                                                );
                                                                            if (
                                                                                Number.isFinite(
                                                                                    at
                                                                                ) &&
                                                                                Number.isFinite(
                                                                                    start
                                                                                )
                                                                            )
                                                                                setRecordingSeek({
                                                                                    seconds:
                                                                                        Math.max(
                                                                                            0,
                                                                                            (at -
                                                                                                start) /
                                                                                                1000
                                                                                        ),
                                                                                    requestId:
                                                                                        Date.now(),
                                                                                });
                                                                        }}
                                                                    >
                                                                        {msg.content}
                                                                    </button>
                                                                    {msg.timestamp && (
                                                                        <div className="text-xs text-muted-foreground mt-1">
                                                                            {(() => {
                                                                                const raw =
                                                                                    msg.timestamp!;
                                                                                const n =
                                                                                    typeof raw ===
                                                                                    'number'
                                                                                        ? raw
                                                                                        : typeof raw ===
                                                                                                'string' &&
                                                                                            /^\d+(\.\d+)?$/.test(
                                                                                                raw
                                                                                            )
                                                                                          ? Number(
                                                                                                raw
                                                                                            )
                                                                                          : NaN;
                                                                                const ms =
                                                                                    !isNaN(n) &&
                                                                                    n < 1e12
                                                                                        ? n * 1000
                                                                                        : !isNaN(n)
                                                                                          ? n
                                                                                          : raw;
                                                                                return new Date(
                                                                                    ms
                                                                                ).toLocaleTimeString();
                                                                            })()}
                                                                        </div>
                                                                    )}
                                                                </div>
                                                            </div>
                                                        )
                                                    )
                                                )}
                                            </div>
                                        )}
                                    </div>
                                </>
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
