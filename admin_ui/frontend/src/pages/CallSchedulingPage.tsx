import { useSearchParams } from 'react-router-dom';
import { PageHeader } from '../components/ui/PageHeader';
import { TabStrip } from '../components/shell/TabStrip';
import HelpTooltip from '../components/ui/HelpTooltip';
import { Field } from '@/components/ui/Field';
import { Button, Select, TextArea, TextInput, Toggle } from '@/components/ui';
import { ShareBar } from '../components/ui/ShareBar';
import { StatusBadge, type BadgeTone } from '../components/ui/StatusBadge';
import { Figure, SummaryCard } from '../components/ui/SummaryCard';
import { formatAgo, formatDateHuman } from '../utils/formatDate';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import axios from 'axios';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import {
    AlertTriangle,
    Ban,
    Clock,
    Copy,
    ExternalLink,
    FileDown,
    Pause,
    Pencil,
    Play,
    Plus,
    RefreshCw,
    RotateCcw,
    Search,
    Square,
    Trash2,
    Upload
} from 'lucide-react';
import { Modal } from '../components/ui/Modal';
import { FormLabel } from '../components/ui/FormComponents';
import { toast } from 'sonner';
import { apiErrorMessage, describeApiError } from '../utils/apiErrors';
import { copyTextToClipboard } from '../utils/clipboard';
import { buildCampaignEditPayload } from '../utils/outboundCampaign';
import {
    InCallToolGroup,
    PhaseToolGroup,
    type InCallToolCall,
    type PhaseToolCall,
} from '../components/calls/ToolExecutionGroups';
import { VicidialRemoteAgentsTab } from '../components/outbound/VicidialRemoteAgentsTab';

type CampaignStatus = 'draft' | 'running' | 'paused' | 'stopped' | 'archived' | 'completed';
type LeadImportIssueRow = { row_number: number; phone_number: string; error_reason?: string; warning_reason?: string };
type LeadImportResult = {
    accepted: number;
    rejected: number;
    duplicates: number;
    errors?: LeadImportIssueRow[];
    error_csv?: string;
    error_csv_truncated?: boolean;
    warnings?: LeadImportIssueRow[];
    warnings_truncated?: boolean;
};

type OutboundMeta = {
    server_timezone: string;
    iana_timezones: string[];
    agents?: Array<{ slug: string; display_name: string; is_default?: boolean }>;
    server_now_iso?: string;
    default_amd_options?: Record<string, any>;
};

type RecordingRow = {
    media_uri: string;
    filename: string;
    size_bytes?: number;
};

type AudioPreviewState = {
    mediaUri: string;
    url: string;
    currentTime: number;
    duration: number;
    playing: boolean;
};

interface OutboundCampaign {
    id: string;
    name: string;
    status: CampaignStatus;
    timezone: string;
    daily_window_start_local: string;
    daily_window_end_local: string;
    max_concurrent: number;
    min_interval_seconds_between_calls: number;
    default_context: string;
    agent_routing_method?: 'ai_agent' | 'ai_context';
    voicemail_drop_enabled?: number | boolean;
    voicemail_drop_media_uri?: string | null;
    consent_enabled?: number | boolean;
    consent_media_uri?: string | null;
    consent_timeout_seconds?: number | null;
    amd_options?: Record<string, any>;
}

export interface GlobalSchedulingSummary {
    generated_at: string; campaigns_active: number;
    leads_total: number; pending: number; leased: number; in_call: number; done: number; attention: number;
    attention_by_category: { unreachable: number; dial_error: number; consent_declined: number };
    today: { dialed: number; reached: number; voicemail: number; failed: number };
    pace_per_hour: number; next_window_starts_at: string | null;
}
export interface CampaignSummary {
    generated_at: string; timezone: string; status: CampaignStatus;
    today: GlobalSchedulingSummary['today'];
    pace: { per_hour: number; window: string; in_window_now: boolean; next_dial_at: string | null; remaining_window_minutes: number | null; next_window_starts_at: string | null };
    totals: { leads_total: number; pending: number; leased: number; in_call: number; done: number; attention: number };
    attention: { total: number; by_category: GlobalSchedulingSummary['attention_by_category'] };
}
export function schedulingForecast(summary: CampaignSummary, now: Date) {
    const nextDial = summary.pace.next_dial_at ? Date.parse(summary.pace.next_dial_at) : NaN;
    const hours = summary.pace.per_hour > 0 ? summary.totals.pending / summary.pace.per_hour : null;
    const finishesInWindow = summary.pace.in_window_now && hours !== null && (summary.pace.remaining_window_minutes === null || hours * 60 <= summary.pace.remaining_window_minutes);
    return {
        nextDialSeconds: Number.isFinite(nextDial) ? Math.max(0, Math.ceil((nextDial - now.getTime()) / 1000)) : null,
        projectedCampaignFinish: finishesInWindow ? new Date(now.getTime() + hours! * 3600000) : null,
        completedPercent: summary.totals.leads_total > 0 ? Math.min(100, Math.max(0, summary.totals.done / summary.totals.leads_total * 100)) : 0,
    };
}
const isAttentionLead = (lead: LeadRow) => lead.state === 'failed' || (lead.state === 'canceled' && ['consent_denied', 'consent_timeout'].includes(lead.last_outcome || ''));
const LEAD_PAGE_SIZE = 50;
const LEAD_STATES = ['pending', 'leased', 'dialing', 'amd_pending', 'in_progress', 'completed', 'failed', 'canceled'] as const;
const LEAD_STATE_LABELS: Record<string, string> = { pending: 'Pending', leased: 'Leased', dialing: 'Dialing', amd_pending: 'Detecting machine', in_progress: 'In call', completed: 'Completed', failed: 'Failed', canceled: 'Ignored' };
const leadStateLabel = (state: string) => LEAD_STATE_LABELS[state] ?? state.replace(/_/g, ' ');
const leadStateBadge = (lead: LeadRow, needsAttention: boolean): { tone: BadgeTone; label: string } => {
    if (needsAttention) return { tone: 'abandoned', label: lead.state === 'failed' ? 'Dial error' : 'Needs attention' };
    if (['dialing', 'amd_pending', 'in_progress'].includes(lead.state)) return { tone: 'completed', label: leadStateLabel(lead.state) };
    return { tone: 'neutral', label: leadStateLabel(lead.state) };
};
const LEAD_OUTCOME_LABELS: Record<string, string> = {
    answered_human: 'Human answered', transferred: 'Transferred', no_input_timeout: 'No response', voicemail_dropped: 'Voicemail',
    machine_detected: 'Machine detected', consent_denied: 'Consent declined', consent_timeout: 'Consent timed out', error: 'Failed',
    no_answer: 'No answer', busy: 'Busy', congestion: 'Congestion', chanunavail: 'Channel unavailable', canceled: 'Canceled',
};
const leadOutcomeLabel = (outcome: string) => LEAD_OUTCOME_LABELS[outcome] ?? outcome.replace(/_/g, ' ');
const leadOutcomeTone = (outcome: string): BadgeTone =>
    ['answered_human'].includes(outcome) ? 'completed'
        : outcome === 'transferred' ? 'transferred'
        : ['error', 'congestion', 'chanunavail'].includes(outcome) ? 'failed'
        : ['consent_denied', 'consent_timeout'].includes(outcome) ? 'abandoned' : 'neutral';
const campaignStatusBadge = (campaign: { status: CampaignStatus }, summary?: CampaignSummary | null): { tone: BadgeTone; label: string } => {
    if (campaign.status === 'running') return summary && !summary.pace.in_window_now && summary.pace.next_window_starts_at ? { tone: 'transferred', label: 'Scheduled' } : { tone: 'completed', label: 'Dialing' };
    if (campaign.status === 'paused') return { tone: 'abandoned', label: 'Paused' };
    return { tone: 'neutral', label: campaign.status.charAt(0).toUpperCase() + campaign.status.slice(1) };
};
/** Server clock without seconds ("5:46 PM"); the header line never jitters per second. */
const formatServerClock = (d: Date, tz: string) => {
    try { return new Intl.DateTimeFormat('en-US', { timeZone: tz, hour: 'numeric', minute: '2-digit' }).format(d); }
    catch { return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
};
const rowButton = 'inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs hover:bg-muted disabled:opacity-50';
const pagerButton = 'min-w-7 rounded-md border px-2 py-1 text-xs hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50';
// Numbered pager: first, last, and the pages around the current one; null marks a gap.
function pageItems(page: number, totalPages: number): (number | null)[] {
    const wanted = new Set([1, totalPages, page - 1, page, page + 1].filter(n => n >= 1 && n <= totalPages));
    const sorted = [...wanted].sort((a, b) => a - b);
    return sorted.flatMap((n, i) => (i > 0 && n - sorted[i - 1] > 1 ? [null, n] : [n]));
}
/** Row/panel ⋯ menu (same details pattern as the agent cards). */
function OverflowMenu({ label, children }: { label: string; children: ReactNode }) {
    return <details className="relative">
        <summary aria-label={label} title={label} className="flex h-8 cursor-pointer list-none items-center rounded-md border px-2 text-sm hover:bg-muted">⋯</summary>
        <div className="absolute right-0 z-10 mt-1 min-w-36 rounded-lg border bg-card p-1 shadow-lg">{children}</div>
    </details>;
}
const OUTCOME_OPTIONS = ['answered_human', 'transferred', 'no_input_timeout', 'voicemail_dropped', 'machine_detected', 'consent_denied', 'consent_timeout', 'error', 'no_answer', 'busy', 'congestion', 'chanunavail', 'canceled'];

interface CampaignStats {
    lead_states?: Record<string, number>;
    attempt_outcomes?: Record<string, number>;
}

interface LeadRow {
    id: string;
    name?: string | null;
    phone_number: string;
    state: string;
    attempt_count: number;
    context_override?: string | null;
    last_outcome?: string | null;
    last_attempt_at_utc?: string | null;

    last_started_at_utc?: string | null;
    last_duration_seconds?: number | null;
    last_outcome_attempt?: string | null;
    last_amd_status?: string | null;
    last_amd_cause?: string | null;
    last_consent_dtmf?: string | null;
    last_context?: string | null;
    last_provider?: string | null;
    last_call_history_call_id?: string | null;
    last_error_message?: string | null;
}

interface CampaignLeadQuery {
    readonly campaignId: string | null;
    readonly page: number;
    readonly state: string;
    readonly search: string;
    readonly outcomes: readonly string[];
    readonly attention: boolean;
    readonly includeArchived: boolean;
}

interface CampaignDetails {
    query: CampaignLeadQuery;
    stats: CampaignStats;
    leads: LeadRow[];
    totalPages: number;
    total: number;
}

const DEFAULT_AMD_OPTIONS = {
    initial_silence_ms: 2000,
    greeting_ms: 2000,
    after_greeting_silence_ms: 1000,
    total_analysis_time_ms: 5000,
    minimum_word_length_ms: 100,
    between_words_silence_ms: 50,
    maximum_number_of_words: 10
};

const DEFAULT_CONSENT_MEDIA_URI = 'sound:ai-generated/aava-consent-default';
const DEFAULT_VOICEMAIL_MEDIA_URI = 'sound:ai-generated/aava-voicemail-default';

const buildDialplanSnippet = (opts: {
    stasisAppName: string;
    voicemailEnabled: boolean;
    consentEnabled: boolean;
}): string => {
    const stasis = opts.stasisAppName || 'asterisk-ai-voice-agent';
    const attemptVar = '${AAVA_ATTEMPT_ID}';
    const amdCauseVar = '${AMDCAUSE}';

    const lines: string[] = [
        '[aava-outbound-amd]',
        'exten => s,1,NoOp(AAVA Outbound AMD hop)',
        ' same => n,NoOp(Attempt=${AAVA_ATTEMPT_ID} Campaign=${AAVA_CAMPAIGN_ID} Lead=${AAVA_LEAD_ID})',
        ' same => n,ExecIf($["${AAVA_AMD_OPTS}" = ""]?Set(AAVA_AMD_OPTS=2000,2000,1000,5000,100,50,10))',
        ' same => n,AMD(${AAVA_AMD_OPTS})',
        ' same => n,NoOp(AMDSTATUS=${AMDSTATUS} AMDCAUSE=${AMDCAUSE})',
        ' ; Guardrails to reduce false MACHINE on silent humans',
        ' same => n,GotoIf($["${AMDCAUSE:0:7}" = "TOOLONG"]?human)',
        ' same => n,GotoIf($["${AMDCAUSE:0:14}" = "INITIALSILENCE"]?human)',
        ' same => n,GotoIf($["${AMDSTATUS}" = "HUMAN"]?human)',
        ' same => n,GotoIf($["${AMDSTATUS}" = "NOTSURE"]?machine)',
        ` ; Campaign: consent_enabled=${opts.consentEnabled ? 'true' : 'false'} voicemail_drop_enabled=${opts.voicemailEnabled ? 'true' : 'false'}`,
    ];

    if (!opts.voicemailEnabled) {
        lines.push(' ; NOTE: voicemail drop is disabled for this campaign; MACHINE/NOTSURE will record machine_detected (no voicemail playback).');
    }
    lines.push(
        ' same => n(machine),GotoIf($["${AAVA_VM_ENABLED}" = "1"]?vm:machine_done)',
        ' same => n(vm),WaitForSilence(1500,3,10)',
        ` same => n(machine_done),Stasis(${stasis},outbound_amd,${attemptVar},MACHINE,${amdCauseVar},,)`,
        ' same => n,Hangup()',
    );

    if (!opts.consentEnabled) {
        lines.push(' ; NOTE: consent gate is disabled for this campaign; HUMAN will connect to AI immediately.');
    }
    lines.push(
        ' ; HUMAN path: optional consent gate (DTMF 1 accept / 2 deny)',
        ' same => n(human),GotoIf($["${AAVA_CONSENT_ENABLED}" = "1"]?consent:human_done)',
        ' same => n(consent),Set(TIMEOUT(response)=${IF($["${AAVA_CONSENT_TIMEOUT}"=""]?5:${AAVA_CONSENT_TIMEOUT})})',
        ' same => n,NoOp(AAVA CONSENT enabled=${AAVA_CONSENT_ENABLED} timeout=${AAVA_CONSENT_TIMEOUT} playback=${AAVA_CONSENT_PLAYBACK})',
        ' ; IMPORTANT: Use Read() with a prompt so DTMF is captured while the consent message plays.',
        ' ; If we Playback() then Read(), DTMF pressed during Playback is consumed and Read() times out.',
        ' same => n,Read(AAVA_CONSENT_DTMF,${AAVA_CONSENT_PLAYBACK},1)',
        ' same => n,NoOp(AAVA CONSENT dtmf=${AAVA_CONSENT_DTMF})',
        ' same => n,GotoIf($["${AAVA_CONSENT_DTMF}" = "1"]?human_ok)',
        ' same => n,GotoIf($["${AAVA_CONSENT_DTMF}" = "2"]?human_denied)',
        ` same => n(human_timeout),Stasis(${stasis},outbound_amd,${attemptVar},HUMAN,${amdCauseVar},,timeout)`,
        ' same => n,Hangup()',
        ` same => n(human_denied),Stasis(${stasis},outbound_amd,${attemptVar},HUMAN,${amdCauseVar},2,denied)`,
        ' same => n,Hangup()',
        ` same => n(human_ok),Stasis(${stasis},outbound_amd,${attemptVar},HUMAN,${amdCauseVar},1,accepted)`,
        ' same => n,Hangup()',
        ` same => n(human_done),Stasis(${stasis},outbound_amd,${attemptVar},HUMAN,${amdCauseVar},,skipped)`,
        ' same => n,Hangup()',
    );

    return lines.join('\n');
};

type DialplanLineGroup = 'consent' | 'voicemail' | 'meta';

const classifyDialplanLine = (line: string): DialplanLineGroup | null => {
    const l = line || '';
    if (l.includes('HARD-DISABLE TEMPLATE') || l.includes('Campaign:') || l.includes('; NOTE:')) return 'meta';
    if (
        l.includes('AAVA_CONSENT') ||
        l.includes('(consent)') ||
        l.includes('CONSENT') ||
        l.includes('(human_timeout)') ||
        l.includes('(human_denied)') ||
        l.includes('(human_ok)') ||
        l.includes('(human_done)')
    )
        return 'consent';
    if (l.includes('AAVA_VM') || l.includes('(vm)') || l.includes('WaitForSilence')) return 'voicemail';
    return null;
};

const _isCommented = (line: string): boolean => /^\s*;/.test(line || '');

const _commentOutLine = (line: string): string => {
    if (!line) return ';';
    if (_isCommented(line)) return line;
    if (/^\s*\[/.test(line)) return line;
    return `; ${line}`;
};

const withinDailyWindow = (nowHHMM: string, startHHMM: string, endHHMM: string): boolean => {
    if (!nowHHMM || !startHHMM || !endHHMM) return true;
    const crossesMidnight = endHHMM < startHHMM;
    if (!crossesMidnight) return nowHHMM >= startHHMM && nowHHMM <= endHHMM;
    return nowHHMM >= startHHMM || nowHHMM <= endHHMM;
};

const timeStringInZone = (timeZone: string, now: Date): string | null => {
    try {
        const parts = new Intl.DateTimeFormat('en-US', {
            timeZone,
            hour: '2-digit',
            minute: '2-digit',
            hour12: false
        }).formatToParts(now);
        const hour = parts.find(p => p.type === 'hour')?.value;
        const minute = parts.find(p => p.type === 'minute')?.value;
        if (!hour || !minute) return null;
        return `${hour}:${minute}`;
    } catch {
        return null;
    }
};

const amdTooltipForKey = (key: string): string => {
    switch (key) {
        case 'initial_silence_ms':
            return 'How long to wait for initial speech/sound before classifying as MACHINE (ms).';
        case 'greeting_ms':
            return 'Max length of the greeting/intro phrase (ms).';
        case 'after_greeting_silence_ms':
            return 'Silence after a short greeting that is sufficient to classify the answer as HUMAN (ms).';
        case 'total_analysis_time_ms':
            return 'Max total time AMD will spend analyzing audio (ms).';
        case 'minimum_word_length_ms':
            return 'Minimum duration of a “word” (ms).';
        case 'between_words_silence_ms':
            return 'Silence between words (ms).';
        case 'maximum_number_of_words':
            return 'Detected words before classifying as MACHINE; the human-first default is 10 to reduce false voicemail drops.';
        case 'silence_threshold':
            return 'Silence threshold (signal level) used by AMD; lower is more sensitive.';
        case 'maximum_word_length_ms':
            return 'Maximum duration of a single “word” (ms).';
        default:
            return 'AMD tuning parameter.';
    }
};

const formatSeconds = (secs: number): string => {
    const s = Math.max(0, Math.floor(secs || 0));
    const mm = String(Math.floor(s / 60)).padStart(2, '0');
    const ss = String(s % 60).padStart(2, '0');
    return `${mm}:${ss}`;
};

const CallSchedulingPage = () => {
    const { confirm } = useConfirmDialog();
    const [searchParams] = useSearchParams();
    const schedulingMode = searchParams.get('tab') === 'vicidial' ? 'vicidial' : 'campaigns';
    const [leadDetailsId, setLeadDetailsId] = useState<string | null>(null);
    const [meta, setMeta] = useState<OutboundMeta | null>(null);
    const [serverOffsetMs, setServerOffsetMs] = useState(0);
    const [clockTick, setClockTick] = useState(0);
    const [vicidialRefresh, setVicidialRefresh] = useState(0);

    const [campaigns, setCampaigns] = useState<OutboundCampaign[]>([]);
    const [selectedCampaignId, setSelectedCampaignId] = useState<string | null>(null);
    const [leadPage, setLeadPage] = useState(1);
    const [leadStateFilter, setLeadStateFilter] = useState('');
    const [leadQuery, setLeadQuery] = useState('');
    const [leadOutcomes, setLeadOutcomes] = useState<readonly string[]>([]);
    const [attentionOnly, setAttentionOnly] = useState(false);
    const [summaryData, setSummaryData] = useState<{ owner: { includeArchived: boolean }; global: GlobalSchedulingSummary | null; campaigns: Record<string, CampaignSummary> } | null>(null);

    const selectedCampaign = useMemo(
        () => campaigns.find(c => c.id === selectedCampaignId) || null,
        [campaigns, selectedCampaignId]
    );

    const [showArchived, setShowArchived] = useState(false);
    const leadView = useMemo<CampaignLeadQuery>(() => ({
        campaignId: selectedCampaign?.id ?? null, page: leadPage, state: leadStateFilter,
        search: leadQuery, outcomes: leadOutcomes, attention: attentionOnly, includeArchived: showArchived,
    }), [selectedCampaign?.id, leadPage, leadStateFilter, leadQuery, leadOutcomes, attentionOnly, showArchived]);
    const listView = useMemo(() => ({ includeArchived: showArchived }), [showArchived]);
    const globalSummary = summaryData?.owner === listView ? summaryData.global : null;
    const campaignSummaries = summaryData?.owner === listView ? summaryData.campaigns : {};
    const selectedSummary = selectedCampaignId ? campaignSummaries[selectedCampaignId] : null;
    const activeLeadView = useRef<CampaignLeadQuery | null>(null);
    const activeListView = useRef<typeof listView | null>(null);
    const detailRequest = useRef<AbortController | null>(null);
    const exportRequest = useRef<AbortController | null>(null);
    const [exportingView, setExportingView] = useState<CampaignLeadQuery | null>(null);
    const listRequest = useRef<AbortController | null>(null);
    const campaignListOwner = useRef<typeof listView | null>(null);
    const [details, setDetails] = useState<CampaignDetails | null>(null);
    const detailsRef = useRef<CampaignDetails | null>(null);
    const [detailsFailure, setDetailsFailure] = useState<{ query: CampaignLeadQuery; message: string } | null>(null);
    const visibleDetails = details?.query === leadView ? details : null;
    const stats = visibleDetails?.stats ?? null;
    const leads = visibleDetails?.leads ?? [];
    const leadTotalPages = visibleDetails?.totalPages ?? 1;
    const leadError = detailsFailure?.query === leadView ? detailsFailure.message : null;
    const leadsLoading = Boolean(leadView.campaignId && !visibleDetails && !leadError);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const setNotice = (n: { type: 'success' | 'error' | 'info'; message: string } | null) => {
        if (!n) return;
        if (n.type === 'success') toast.success(n.message);
        else if (n.type === 'error') toast.error(n.message);
        else toast.info(n.message);
    };
    const [lastLeadImport, setLastLeadImport] = useState<LeadImportResult | null>(null);
    const [recordingsLibrary, setRecordingsLibrary] = useState<RecordingRow[]>([]);
    const [audioPreview, setAudioPreview] = useState<AudioPreviewState | null>(null);
    const [audioPreviewTick, setAudioPreviewTick] = useState(0);

    const [showCampaignModal, setShowCampaignModal] = useState(false);
    const [campaignModalMode, setCampaignModalMode] = useState<'create' | 'edit'>('create');
    const [campaignModalStep, setCampaignModalStep] = useState<'settings' | 'leads' | 'recordings' | 'setup' | 'advanced'>('settings');
    const [dialplanNeedsReview, setDialplanNeedsReview] = useState(false);

    const [pendingImportFile, setPendingImportFile] = useState<File | null>(null);
    const [pendingVoicemailFile, setPendingVoicemailFile] = useState<File | null>(null);
    const [pendingConsentFile, setPendingConsentFile] = useState<File | null>(null);
    const [manualLeadForm, setManualLeadForm] = useState({
        name: '',
        phone_number: '',
        agent: '',
        timezone: '',
        caller_id: '',
        custom_vars: '{}'
    });

    const [recycleLeadRow, setRecycleLeadRow] = useState<LeadRow | null>(null);
    const [recycleMode, setRecycleMode] = useState<'redial' | 'reset'>('redial');

    const [callHistoryModalId, setCallHistoryModalId] = useState<string | null>(null);
    const [callHistoryLoading, setCallHistoryLoading] = useState(false);
    const [callHistoryError, setCallHistoryError] = useState<string | null>(null);
    const [callHistoryRecord, setCallHistoryRecord] = useState<any | null>(null);

    // Invalidate ownership before a new view can receive events or old promises settle.
    useLayoutEffect(() => {
        activeLeadView.current = leadView;
        setRecycleLeadRow(null);
        setLeadDetailsId(null);
        return () => {
            activeLeadView.current = null;
            exportRequest.current?.abort();
            detailRequest.current?.abort();
            detailRequest.current = null;
        };
    }, [leadView]);

    useLayoutEffect(() => {
        detailsRef.current = details;
    }, [details]);

    useLayoutEffect(() => {
        activeListView.current = listView;
        campaignListOwner.current = null;
        // Revoke the previous list selection before passive detail reads can run.
        activeLeadView.current = null;
        detailRequest.current?.abort();
        detailRequest.current = null;
        setSelectedCampaignId(null);
        setLeadPage(1);
        setCampaigns(current => current.length ? [] : current);
        return () => {
            activeListView.current = null;
            listRequest.current?.abort();
            listRequest.current = null;
        };
    }, [listView]);

    const ownsLead = useCallback((view: CampaignLeadQuery, leadId: string) => (
        activeLeadView.current === view && detailsRef.current?.query === view &&
        detailsRef.current.leads.some(lead => lead.id === leadId)
    ), []);

    const ianaTimezones = useMemo(() => meta?.iana_timezones || [], [meta]);
    const defaultAmdOptions = useMemo(() => {
        const raw = meta?.default_amd_options;
        if (raw && typeof raw === 'object') return { ...DEFAULT_AMD_OPTIONS, ...raw };
        return { ...DEFAULT_AMD_OPTIONS };
    }, [meta?.default_amd_options]);
    const defaultAgentSlug = useMemo(
        () => meta?.agents?.find(agent => agent.is_default)?.slug || meta?.agents?.[0]?.slug || 'default',
        [meta?.agents]
    );
    const isTimezoneValid = (tz: string) => {
        const t = (tz || '').trim();
        if (!t) return false;
        if (t.toUpperCase() === 'UTC') return true;
        return ianaTimezones.includes(t);
    };

    const serverNow = useMemo(() => new Date(Date.now() + serverOffsetMs), [serverOffsetMs, clockTick]);
    const serverTz = (meta?.server_timezone || 'UTC').trim() || 'UTC';
    const selectedTz = (selectedCampaign?.timezone || 'UTC').trim() || 'UTC';
    const formatClock = (d: Date, tz: string) => {
        try {
            return new Intl.DateTimeFormat('en-US', {
                timeZone: tz,
                hour: '2-digit',
                minute: '2-digit',
                second: '2-digit'
            }).format(d);
        } catch {
            return d.toLocaleTimeString();
        }
    };

    const formatServerMoment = (iso: string | number) => `${new Intl.DateTimeFormat('en-US', { timeZone: serverTz, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }).format(new Date(iso))} ${serverTz}`;

    const windowInfo = useMemo(() => {
        if (!selectedCampaign) return null;
        const nowLocal = timeStringInZone(selectedCampaign.timezone || 'UTC', serverNow);
        if (!nowLocal) return null;
        const within = withinDailyWindow(nowLocal, selectedCampaign.daily_window_start_local, selectedCampaign.daily_window_end_local);
        return { nowLocal, within };
    }, [selectedCampaign, serverNow]);

    const selectedVoicemailEnabled = Boolean((selectedCampaign as any)?.voicemail_drop_enabled ?? true);
    const selectedConsentEnabled = Boolean((selectedCampaign as any)?.consent_enabled ?? false);

    const statusInfo = useMemo(() => {
        if (!selectedCampaign) return null;
        const within = windowInfo?.within ?? true;
        const missing: string[] = [];
        if (selectedVoicemailEnabled && !(selectedCampaign.voicemail_drop_media_uri || '').trim()) missing.push('Voicemail recording missing');
        if (selectedConsentEnabled && !(((selectedCampaign as any).consent_media_uri || '') as string).trim()) missing.push('Consent recording missing');
        if (stats) {
            const pending = stats.lead_states?.pending || 0;
            const canceled = stats.lead_states?.canceled || 0;
            if (pending <= 0) missing.push(`No pending leads${canceled ? ` (canceled: ${canceled})` : ''}`);
        }
        return { within, missing };
    }, [selectedCampaign, windowInfo?.within, selectedVoicemailEnabled, selectedConsentEnabled, stats]);

    const [createForm, setCreateForm] = useState({
        name: '',
        timezone: 'UTC',
        daily_window_start_local: '09:00',
        daily_window_end_local: '17:00',
        max_concurrent: 1,
        min_interval_seconds_between_calls: 5,
        default_context: defaultAgentSlug,
        voicemail_drop_enabled: true,
        voicemail_drop_media_uri: DEFAULT_VOICEMAIL_MEDIA_URI,
        consent_enabled: false,
        consent_media_uri: '',
        consent_timeout_seconds: 5,
        amd_options: { ...DEFAULT_AMD_OPTIONS } as Record<string, any>
    });

    const [editForm, setEditForm] = useState({ ...createForm });

    const modalTimezone = (campaignModalMode === 'create' ? createForm.timezone : editForm.timezone) || 'UTC';
    const modalTimezoneValid = isTimezoneValid(modalTimezone);
    const modalForm = campaignModalMode === 'create' ? createForm : editForm;
    const modalConsentEnabled = Boolean((modalForm as any)?.consent_enabled);
    const modalVoicemailEnabled = Boolean((modalForm as any)?.voicemail_drop_enabled);
    const modalDialplanSnippet = buildDialplanSnippet({
        stasisAppName: 'asterisk-ai-voice-agent',
        consentEnabled: modalConsentEnabled,
        voicemailEnabled: modalVoicemailEnabled,
    });
    const modalDialplanSnippetForDisplayAndCopy = useMemo(() => {
        const lines = modalDialplanSnippet.split('\n');
        return lines
            .map(line => {
                const group = classifyDialplanLine(line);
                const isInactive =
                    (group === 'consent' && !modalConsentEnabled) || (group === 'voicemail' && !modalVoicemailEnabled);
                if (!isInactive) return line;

                if (group === 'consent' && !modalConsentEnabled) {
                    if (line.includes(' same => n(human),')) return ' same => n(human),Goto(human_done)';
                    if (line.includes(' same => n(human_done),')) return line;
                }

                if (group === 'voicemail' && !modalVoicemailEnabled) {
                    if (line.includes(' same => n(machine),')) return ' same => n(machine),Goto(machine_done)';
                }

                return _commentOutLine(line);
            })
            .join('\n');
    }, [modalDialplanSnippet, modalConsentEnabled, modalVoicemailEnabled]);

    useEffect(() => {
        const id = setInterval(() => setClockTick(t => t + 1), 1000);
        return () => clearInterval(id);
    }, []);

    useEffect(() => {
        if (!audioPreview?.playing) return;
        const id = setInterval(() => setAudioPreviewTick(t => t + 1), 200);
        return () => clearInterval(id);
    }, [audioPreview?.playing]);

    useEffect(() => {
        // Keep UI reactive while playing (audio element drives time updates too, but this helps)
        if (!audioPreview?.playing) return;
        setAudioPreview(prev => prev ? ({ ...prev }) : prev);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [audioPreviewTick]);

    useEffect(() => {
        // Stop preview when modal closes (avoids surprising background audio).
        if (showCampaignModal) return;
        if (!audioPreview) return;
        try {
            const existing = document.getElementById('aava-audio-preview') as HTMLAudioElement | null;
            if (existing) {
                existing.pause();
                existing.currentTime = 0;
            }
        } catch {
            // ignore
        }
        try {
            URL.revokeObjectURL(audioPreview.url);
        } catch {
            // ignore
        }
        setAudioPreview(null);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [showCampaignModal]);

    const refreshMeta = async () => {
        const res = await axios.get('/api/outbound/meta');
        setMeta(res.data || null);
        try {
            const serverNowIso = res.data?.server_now_iso;
            if (serverNowIso) {
                const serverNowUtc = new Date(serverNowIso).getTime();
                const clientNowUtc = Date.now();
                setServerOffsetMs(serverNowUtc - clientNowUtc);
            }
        } catch {
            // ignore
        }
        const serverTzName = (res.data?.server_timezone || '').trim();
        if (serverTzName) {
            setCreateForm(prev => ((prev.timezone || '').trim() && prev.timezone !== 'UTC' ? prev : { ...prev, timezone: serverTzName }));
        }
        const amdDefaults = res.data?.default_amd_options;
        if (amdDefaults && typeof amdDefaults === 'object') {
            setCreateForm(prev => {
                const keys = Object.keys(prev.amd_options || {});
                if (keys.length) return prev;
                return { ...prev, amd_options: { ...DEFAULT_AMD_OPTIONS, ...amdDefaults } };
            });
        }
    };

    const refreshRecordingsLibrary = async () => {
        try {
            const res = await axios.get('/api/outbound/recordings');
            setRecordingsLibrary(Array.isArray(res.data) ? res.data : []);
        } catch {
            setRecordingsLibrary([]);
        }
    };

    const refreshCampaigns = useCallback(async (skipIfPending = false) => {
        if (activeListView.current !== listView || (skipIfPending && listRequest.current)) return;
        listRequest.current?.abort();
        const controller = new AbortController();
        listRequest.current = controller;
        try {
            const res = await axios.get<OutboundCampaign[]>('/api/outbound/campaigns', {
                params: { include_archived: listView.includeArchived }, signal: controller.signal, timeout: 15000,
            });
            if (controller.signal.aborted || listRequest.current !== controller || activeListView.current !== listView) return;
            const list = res.data || [];
            campaignListOwner.current = listView;
            setCampaigns(list);
            setSelectedCampaignId(current => list.some(c => c.id === current) ? current : list[0]?.id ?? null);
        } catch (error) {
            if (!controller.signal.aborted && listRequest.current === controller && activeListView.current === listView) throw error;
        } finally {
            if (listRequest.current === controller) listRequest.current = null;
        }
    }, [listView]);

    useEffect(() => {
        if (campaigns.length && campaignListOwner.current !== listView) return;
        const controller = new AbortController();
        const options = { signal: controller.signal, timeout: 15000 };
        const currentData = (current: typeof summaryData) => current?.owner === listView ? current : { owner: listView, global: null, campaigns: {} };
        // Each result updates independently; a slow campaign cannot hold the global queue hostage.
        void axios.get<GlobalSchedulingSummary>('/api/outbound/summary', options).then(response => {
            if (!controller.signal.aborted) setSummaryData(current => ({ ...currentData(current), global: response.data }));
        }).catch(() => { if (!controller.signal.aborted) setSummaryData(current => ({ ...currentData(current), global: null })); });
        for (const campaign of campaigns) {
            void axios.get<CampaignSummary>(`/api/outbound/campaigns/${campaign.id}/summary`, options).then(response => {
                if (!controller.signal.aborted) setSummaryData(current => { const data = currentData(current); return { ...data, campaigns: { ...data.campaigns, [campaign.id]: response.data } }; });
            }).catch(() => {
                if (!controller.signal.aborted) setSummaryData(current => { const data = currentData(current); const next = { ...data.campaigns }; delete next[campaign.id]; return { ...data, campaigns: next }; });
            });
        }
        return () => controller.abort();
    }, [campaigns, listView]);

    const refreshCampaignDetails = useCallback(async (campaignId: string, skipIfPending = false) => {
        if (leadView.campaignId !== campaignId || activeLeadView.current !== leadView || (skipIfPending && detailRequest.current)) return;
        detailRequest.current?.abort();
        const controller = new AbortController();
        detailRequest.current = controller;
        const isCurrent = () => !controller.signal.aborted && detailRequest.current === controller && activeLeadView.current === leadView;
        setDetailsFailure(null);
        try {
            const [statsRes, leadsRes] = await Promise.all([
                axios.get<CampaignStats>(`/api/outbound/campaigns/${campaignId}/stats`, { signal: controller.signal, timeout: 15000 }),
                axios.get<{ leads: LeadRow[]; total_pages: number; total: number }>(`/api/outbound/campaigns/${campaignId}/leads`, {
                    params: { page: leadView.page, page_size: 50, state: leadView.state || undefined, q: leadView.search || undefined, last_outcome: leadView.outcomes.length ? leadView.outcomes : undefined, attention: leadView.attention || undefined },
                    paramsSerializer: { indexes: null },
                    signal: controller.signal, timeout: 15000,
                }),
            ]);
            if (!isCurrent()) return;
            setDetails({ query: leadView, stats: statsRes.data || {}, leads: leadsRes.data?.leads || [], totalPages: leadsRes.data?.total_pages || 1, total: leadsRes.data?.total ?? leadsRes.data?.leads?.length ?? 0 });
        } catch (error) {
            if (!isCurrent()) return;
            setDetails(null);
            setDetailsFailure({ query: leadView, message: apiErrorMessage(error, 'Unable to load campaign leads and statistics.') });
            controller.abort();
        } finally {
            if (detailRequest.current === controller) detailRequest.current = null;
        }
    }, [leadView]);

    useEffect(() => {
        let mounted = true;
        (async () => {
            try {
                setLoading(true);
                await refreshMeta();
                await refreshRecordingsLibrary();
                await refreshCampaigns();
                setError(null);
            } catch (e: any) {
                if (mounted) setError(e?.response?.data?.detail || e?.message || 'Failed to load campaigns');
            } finally {
                if (mounted) setLoading(false);
            }
        })();
        return () => {
            mounted = false;
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [showArchived]);

    useEffect(() => {
        const campaignId = leadView.campaignId;
        if (!campaignId) return;
        let stop = false;
        void refreshCampaignDetails(campaignId);
        const interval = setInterval(async () => {
            if (stop) return;
            try {
                await refreshCampaigns(true);
            } catch {
                // The selected campaign's detail endpoints may still be available.
            }
            if (!stop) await refreshCampaignDetails(campaignId, true);
        }, 5000);
        return () => {
            stop = true;
            clearInterval(interval);
        };
    }, [leadView, refreshCampaignDetails, refreshCampaigns]);

    const openCreate = () => {
        setCampaignModalMode('create');
        setCampaignModalStep('settings');
        setDialplanNeedsReview(false);
        setPendingImportFile(null);
        setPendingVoicemailFile(null);
        setPendingConsentFile(null);
        setLastLeadImport(null);
        setManualLeadForm({
            name: '',
            phone_number: '',
            agent: defaultAgentSlug,
            timezone: serverTz || 'UTC',
            caller_id: '',
            custom_vars: '{}'
        });
        setCreateForm({
            name: '',
            timezone: serverTz || 'UTC',
            daily_window_start_local: '09:00',
            daily_window_end_local: '17:00',
            max_concurrent: 1,
            min_interval_seconds_between_calls: 5,
            default_context: defaultAgentSlug,
            voicemail_drop_enabled: true,
            voicemail_drop_media_uri: DEFAULT_VOICEMAIL_MEDIA_URI,
            consent_enabled: false,
            consent_media_uri: '',
            consent_timeout_seconds: 5,
            amd_options: { ...defaultAmdOptions }
        });
        setShowCampaignModal(true);
    };

    const openEdit = () => {
        if (!selectedCampaign) return;
        setCampaignModalMode('edit');
        setCampaignModalStep('settings');
        setDialplanNeedsReview(false);
        setManualLeadForm({
            name: '',
            phone_number: '',
            agent: selectedCampaign.default_context || defaultAgentSlug,
            timezone: selectedCampaign.timezone || serverTz || 'UTC',
            caller_id: '',
            custom_vars: '{}'
        });
        setEditForm({
            name: selectedCampaign.name || '',
            timezone: selectedCampaign.timezone || 'UTC',
            daily_window_start_local: selectedCampaign.daily_window_start_local || '09:00',
            daily_window_end_local: selectedCampaign.daily_window_end_local || '17:00',
            max_concurrent: selectedCampaign.max_concurrent || 1,
            min_interval_seconds_between_calls: selectedCampaign.min_interval_seconds_between_calls || 5,
            default_context: selectedCampaign.default_context || defaultAgentSlug,
            voicemail_drop_enabled: Boolean((selectedCampaign as any).voicemail_drop_enabled ?? true),
            voicemail_drop_media_uri: (selectedCampaign.voicemail_drop_media_uri || '').trim(),
            consent_enabled: Boolean((selectedCampaign as any).consent_enabled ?? false),
            consent_media_uri: String((selectedCampaign as any).consent_media_uri || '').trim(),
            consent_timeout_seconds: Number((selectedCampaign as any).consent_timeout_seconds ?? 5),
            amd_options:
                Object.keys(((selectedCampaign as any).amd_options || {}) as Record<string, any>).length > 0
                    ? ((selectedCampaign as any).amd_options || {})
                    : { ...defaultAmdOptions }
        });
        setShowCampaignModal(true);
    };

    const uploadRecordingToLibrary = async (kind: 'voicemail' | 'consent', file: File): Promise<string> => {
        const formData = new FormData();
        formData.append('file', file);
        const res = await axios.post(`/api/outbound/recordings/upload?kind=${encodeURIComponent(kind)}`, formData, {
            headers: { 'Content-Type': 'multipart/form-data' }
        });
        const mediaUri = String(res.data?.media_uri || '').trim();
        if (!mediaUri) throw new Error('Upload succeeded but media_uri missing in response');
        await refreshRecordingsLibrary();
        return mediaUri;
    };

    const createCampaign = async () => {
        try {
            const payload: any = { ...createForm };
            if (payload.voicemail_drop_enabled && !(payload.voicemail_drop_media_uri || '').trim()) {
                payload.voicemail_drop_media_uri = DEFAULT_VOICEMAIL_MEDIA_URI;
            }
            if (payload.consent_enabled && !(payload.consent_media_uri || '').trim()) {
                payload.consent_media_uri = DEFAULT_CONSENT_MEDIA_URI;
            }
            if (payload.consent_enabled && pendingConsentFile) {
                payload.consent_media_uri = await uploadRecordingToLibrary('consent', pendingConsentFile);
            }
            if (payload.voicemail_drop_enabled && pendingVoicemailFile) {
                payload.voicemail_drop_media_uri = await uploadRecordingToLibrary('voicemail', pendingVoicemailFile);
            }

            const res = await axios.post('/api/outbound/campaigns', payload);
            const campaignId = res.data.id as string;
            if (pendingImportFile) {
                await importLeads(campaignId, pendingImportFile);
            }

            await refreshCampaigns();
            setSelectedCampaignId(campaignId);
            setShowCampaignModal(false);
            setCampaignModalStep('settings');
            setPendingImportFile(null);
            setPendingVoicemailFile(null);
            setPendingConsentFile(null);
            setNotice({ type: 'success', message: 'Campaign created' });
            setCreateForm({
                name: '',
                timezone: serverTz,
                daily_window_start_local: '09:00',
                daily_window_end_local: '17:00',
                max_concurrent: 1,
                min_interval_seconds_between_calls: 5,
                default_context: defaultAgentSlug,
                voicemail_drop_enabled: true,
                voicemail_drop_media_uri: DEFAULT_VOICEMAIL_MEDIA_URI,
                consent_enabled: false,
                consent_media_uri: '',
                consent_timeout_seconds: 5,
                amd_options: {}
            });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to create campaign' });
        }
    };

    const saveEdit = async () => {
        if (!selectedCampaign) return;
        try {
            const payload = buildCampaignEditPayload(editForm, selectedCampaign.default_context);
            await axios.patch(`/api/outbound/campaigns/${selectedCampaign.id}`, payload);
            await refreshCampaigns();
            await refreshCampaignDetails(selectedCampaign.id);
            setNotice({ type: 'success', message: 'Campaign updated' });
            setShowCampaignModal(false);
            setCampaignModalStep('settings');
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to update campaign' });
        }
    };

    const setStatus = async (campaignId: string, status: CampaignStatus, cancel_pending: boolean = false) => {
        try {
            await axios.post(`/api/outbound/campaigns/${campaignId}/status`, { status, cancel_pending });
            await refreshCampaigns();
            await refreshCampaignDetails(campaignId);
            setNotice({ type: 'success', message: `Campaign status set to ${status}` });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to update campaign status' });
        }
    };

    const cloneCampaign = async (campaignId: string) => {
        try {
            const res = await axios.post(`/api/outbound/campaigns/${campaignId}/clone`);
            await refreshCampaigns();
            setSelectedCampaignId(res.data.id);
            setNotice({ type: 'success', message: 'Campaign cloned' });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to clone campaign' });
        }
    };

    const archiveCampaign = async (campaignId: string) => {
        const owner = activeLeadView.current;
        const confirmed = await confirm({ title: 'Archive campaign?', description: 'Archive this campaign? It stops dialing and moves to the archived list.', confirmText: 'Archive' });
        if (!confirmed || activeLeadView.current !== owner) return;
        try {
            await axios.post(`/api/outbound/campaigns/${campaignId}/archive`);
            await refreshCampaigns();
            setSelectedCampaignId(current => current === campaignId ? null : current);
            setNotice({ type: 'success', message: 'Campaign archived' });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to archive campaign' });
        }
    };

    const deleteCampaign = async (campaignId: string) => {
        try {
            await axios.delete(`/api/outbound/campaigns/${campaignId}`);
            await refreshCampaigns();
            setSelectedCampaignId(current => current === campaignId ? null : current);
            setNotice({ type: 'success', message: 'Campaign deleted' });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to delete campaign' });
        }
    };

    const importLeads = async (campaignId: string, file: File) => {
        const formData = new FormData();
        formData.append('file', file);
        try {
            const res = await axios.post(`/api/outbound/campaigns/${campaignId}/leads/import?skip_existing=true`, formData, {
                headers: { 'Content-Type': 'multipart/form-data' }
            });
            const data = res.data;
            setLastLeadImport(data);
            await refreshCampaignDetails(campaignId);
            const warnCount = Array.isArray(data?.warnings) ? data.warnings.length : 0;
            setNotice({
                type: data.rejected > 0 || warnCount > 0 ? 'info' : 'success',
                message: `Imported leads: accepted=${data.accepted}, rejected=${data.rejected}, duplicates=${data.duplicates}${warnCount > 0 ? `, warnings=${warnCount}` : ''}`
            });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to import leads' });
        }
    };

    const addManualLead = async () => {
        if (!selectedCampaign) return;
        try {
            let customVars: Record<string, unknown> = {};
            const rawCustomVars = (manualLeadForm.custom_vars || '').trim();
            if (rawCustomVars) {
                customVars = JSON.parse(rawCustomVars);
                if (!customVars || Array.isArray(customVars) || typeof customVars !== 'object') {
                    throw new Error('Custom variables must be a JSON object');
                }
            }
            const res = await axios.post(
                `/api/outbound/campaigns/${selectedCampaign.id}/leads`,
                {
                    name: manualLeadForm.name.trim() || null,
                    phone_number: manualLeadForm.phone_number.trim(),
                    agent: manualLeadForm.agent || selectedCampaign.default_context,
                    timezone: manualLeadForm.timezone || selectedCampaign.timezone,
                    caller_id: manualLeadForm.caller_id.trim() || null,
                    custom_vars: customVars
                }
            );
            const data = res.data as LeadImportResult;
            setLastLeadImport(data);
            await refreshCampaignDetails(selectedCampaign.id);
            if ((data.accepted || 0) > 0) {
                setManualLeadForm(prev => ({
                    ...prev,
                    name: '',
                    phone_number: '',
                    caller_id: '',
                    custom_vars: '{}'
                }));
                const warning = data.warnings?.[0]?.warning_reason;
                setNotice({
                    type: warning ? 'info' : 'success',
                    message: warning ? `Lead added with warning: ${warning}` : 'Lead added'
                });
            } else if ((data.duplicates || 0) > 0) {
                setNotice({ type: 'info', message: 'That phone number already exists in this campaign' });
            } else {
                setNotice({ type: 'error', message: data.errors?.[0]?.error_reason || 'Lead was not added' });
            }
        } catch (e: unknown) {
            const error = describeApiError(e);
            setNotice({
                type: 'error',
                message: error.detail || error.message || 'Failed to add lead'
            });
        }
    };

    const downloadImportErrorCsv = () => {
        if (!lastLeadImport?.error_csv) return;
        const blob = new Blob([lastLeadImport.error_csv], { type: 'text/csv;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `outbound_import_errors_${new Date().toISOString().slice(0, 19)}.csv`;
        a.click();
        URL.revokeObjectURL(url);
    };

    // Unused media upload/preview functions removed

    const previewRecordingByUri = async (mediaUri: string) => {
        const uri = (mediaUri || '').trim();
        if (!uri) return;

        // Toggle: if already previewing this uri, stop it.
        if (audioPreview?.mediaUri === uri && audioPreview.playing) {
            try {
                const existing = document.getElementById('aava-audio-preview') as HTMLAudioElement | null;
                if (existing) {
                    existing.pause();
                    existing.currentTime = 0;
                }
            } catch {
                // ignore
            }
            try {
                URL.revokeObjectURL(audioPreview.url);
            } catch {
                // ignore
            }
            setAudioPreview(null);
            return;
        }

        // Stop any existing preview.
        if (audioPreview) {
            try {
                const existing = document.getElementById('aava-audio-preview') as HTMLAudioElement | null;
                if (existing) {
                    existing.pause();
                    existing.currentTime = 0;
                }
            } catch {
                // ignore
            }
            try {
                URL.revokeObjectURL(audioPreview.url);
            } catch {
                // ignore
            }
            setAudioPreview(null);
        }

        try {
            const res = await axios.get('/api/outbound/recordings/preview.wav', {
                params: { media_uri: uri },
                responseType: 'blob'
            });
            const url = URL.createObjectURL(res.data);

            // Create (or reuse) a single hidden audio element so we can track progress.
            let audio = document.getElementById('aava-audio-preview') as HTMLAudioElement | null;
            if (!audio) {
                audio = document.createElement('audio');
                audio.id = 'aava-audio-preview';
                audio.style.display = 'none';
                document.body.appendChild(audio);
            }
            audio.src = url;

            const onEnded = () => {
                try {
                    URL.revokeObjectURL(url);
                } catch {
                    // ignore
                }
                setAudioPreview(null);
            };
            const onTimeUpdate = () => {
                setAudioPreview(prev => {
                    if (!prev || prev.url !== url) return prev;
                    return {
                        ...prev,
                        currentTime: Number(audio?.currentTime || 0),
                        duration: Number(audio?.duration || prev.duration || 0),
                    };
                });
            };
            audio.onended = onEnded;
            audio.ontimeupdate = onTimeUpdate;

            setAudioPreview({
                mediaUri: uri,
                url,
                currentTime: 0,
                duration: 0,
                playing: true,
            });
            await audio.play();
        } catch (e: any) {
            setAudioPreview(null);
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to preview recording' });
        }
    };

    const setRecordingUri = async (kind: 'voicemail' | 'consent', mediaUri: string) => {
        const uri = (mediaUri || '').trim();
        if (campaignModalMode === 'create') {
            setCreateForm(prev => ({ ...prev, ...(kind === 'voicemail' ? { voicemail_drop_media_uri: uri } : { consent_media_uri: uri }) }));
            return;
        }
        if (!selectedCampaign) return;
        try {
            await axios.patch(`/api/outbound/campaigns/${selectedCampaign.id}`, kind === 'voicemail' ? { voicemail_drop_media_uri: uri } : { consent_media_uri: uri });
            await refreshCampaigns();
            await refreshCampaignDetails(selectedCampaign.id);
            setEditForm(prev => ({ ...prev, ...(kind === 'voicemail' ? { voicemail_drop_media_uri: uri } : { consent_media_uri: uri }) }));
            setNotice({ type: 'success', message: `${kind === 'voicemail' ? 'Voicemail' : 'Consent'} recording updated` });
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to update recording' });
        }
    };

    const downloadSampleCsv = async () => {
        try {
            const res = await axios.get('/api/outbound/sample.csv', { responseType: 'blob' });
            const url = URL.createObjectURL(res.data);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'outbound_sample_leads.csv';
            a.click();
            URL.revokeObjectURL(url);
        } catch (e: any) {
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to download sample CSV' });
        }
    };

    const ignoreLead = async (leadId: string) => {
        const owner = leadView;
        if (!ownsLead(owner, leadId)) return;
        const confirmed = await confirm({ title: 'Ignore lead?', description: 'Ignore this lead? AVA will not dial it again until you restore it.', confirmText: 'Ignore' });
        if (!confirmed || !ownsLead(owner, leadId)) return;
        try {
            await axios.post(`/api/outbound/leads/${leadId}/ignore`);
            if (activeLeadView.current !== owner) return;
            if (owner.campaignId) await refreshCampaignDetails(owner.campaignId);
            if (activeLeadView.current !== owner) return;
            setNotice({ type: 'success', message: 'Lead ignored (canceled). Use Restore to re-dial.' });
        } catch (e: any) {
            if (activeLeadView.current !== owner) return;
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to ignore lead' });
        }
    };

    const recycleLead = async (leadId: string, mode: 'redial' | 'reset') => {
        const owner = leadView;
        if (!ownsLead(owner, leadId)) return;
        try {
            await axios.post(`/api/outbound/leads/${leadId}/recycle`, { mode });
            if (activeLeadView.current !== owner) return;
            if (owner.campaignId) await refreshCampaignDetails(owner.campaignId);
            if (activeLeadView.current !== owner) return;
            setNotice({ type: 'success', message: mode === 'reset' ? 'Lead reset and re-queued' : 'Lead re-queued for re-dial' });
        } catch (e: any) {
            if (activeLeadView.current !== owner) return;
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to recycle lead' });
        }
    };

    const deleteLead = async (leadId: string) => {
        const owner = leadView;
        if (!ownsLead(owner, leadId)) return;
        const confirmed = await confirm({
            title: 'Delete Lead?',
            description: 'Delete this lead and all its attempts? This cannot be undone.',
            confirmText: 'Delete',
            variant: 'destructive'
        });
        if (!confirmed || !ownsLead(owner, leadId)) return;
        try {
            await axios.delete(`/api/outbound/leads/${leadId}`);
            if (activeLeadView.current !== owner) return;
            if (owner.campaignId) await refreshCampaignDetails(owner.campaignId);
            if (activeLeadView.current !== owner) return;
            setNotice({ type: 'success', message: 'Lead deleted' });
        } catch (e: any) {
            if (activeLeadView.current !== owner) return;
            setNotice({ type: 'error', message: e?.response?.data?.detail || e?.message || 'Failed to delete lead' });
        }
    };

    const openCallHistory = async (callRecordId: string) => {
        setCallHistoryModalId(callRecordId);
        setCallHistoryLoading(true);
        setCallHistoryError(null);
        setCallHistoryRecord(null);
        try {
            const res = await axios.get(`/api/calls/${callRecordId}`);
            setCallHistoryRecord(res.data);
        } catch (e: any) {
            setCallHistoryError(e?.response?.data?.detail || e?.message || 'Failed to load call history');
        } finally {
            setCallHistoryLoading(false);
        }
    };

    const renderLeadTime = (iso?: string | null) => {
        if (!iso || !selectedCampaign) return '—';
        try {
            const date = new Date(iso);
            const timeZone = selectedCampaign.timezone || 'UTC';
            const day = new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);
            return `${new Intl.DateTimeFormat('en-US', { timeZone, hour: 'numeric', minute: '2-digit' }).format(date)} · ${formatDateHuman(`${day}T12:00:00`)}`;
        } catch {
            return formatDateHuman(iso) || '—';
        }
    };

    const renderDuration = (seconds?: number | null) => {
        if (seconds == null) return '-';
        const s = Math.max(0, Math.floor(seconds));
        if (s < 60) return `${s}s`;
        const m = Math.floor(s / 60);
        const r = s % 60;
        return `${m}m ${r}s`;
    };

    const exportLeads = async () => {
        const owner = leadView;
        if (!owner.campaignId || activeLeadView.current !== owner || exportingView === owner) return;
        exportRequest.current?.abort();
        const controller = new AbortController(); exportRequest.current = controller; setExportingView(owner);
        try {
            const exported: LeadRow[] = []; let page = 1; let pages = 1;
            do {
                const response = await axios.get<{ leads: LeadRow[]; total_pages: number }>(`/api/outbound/campaigns/${owner.campaignId}/leads`, {
                    params: { page, page_size: 200, state: owner.state || undefined, q: owner.search || undefined, last_outcome: owner.outcomes.length ? owner.outcomes : undefined, attention: owner.attention || undefined },
                    paramsSerializer: { indexes: null }, signal: controller.signal, timeout: 15000,
                });
                if (controller.signal.aborted || activeLeadView.current !== owner) return;
                exported.push(...response.data.leads); pages = response.data.total_pages; page += 1;
            } while (page <= pages);
            const cell = (value: unknown) => { const text = String(value ?? ''); return `"${(/^(?:[\t\r\n]|\s*[=+@-])/.test(text) ? "'" + text : text).replace(/"/g, '""')}"`; };
            const csv = [['Name', 'Number', 'State', 'Agent', 'Attempts', 'Last outcome', 'Last attempt'], ...exported.map(lead => [lead.name, lead.phone_number, lead.state, lead.context_override, lead.attempt_count, lead.last_outcome, lead.last_attempt_at_utc])].map(row => row.map(cell).join(',')).join('\r\n');
            const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }));
            try { const link = document.createElement('a'); link.href = url; link.download = `campaign-${owner.campaignId}-leads.csv`; link.click(); } finally { URL.revokeObjectURL(url); }
        } catch (error) {
            if (!controller.signal.aborted && activeLeadView.current === owner) toast.error(apiErrorMessage(error, 'Unable to export leads'));
        } finally { if (exportRequest.current === controller) { exportRequest.current = null; setExportingView(null); } }
    };

    const applyOutcomeFilter = (outcomes: readonly string[]) => { setLeadOutcomes(outcomes); setAttentionOnly(false); setLeadStateFilter(''); setLeadPage(1); };
    const showAttentionLeads = () => { setAttentionOnly(true); setLeadStateFilter(''); setLeadOutcomes([]); setLeadPage(1); };
    const nextDialSeconds = selectedSummary ? schedulingForecast(selectedSummary, serverNow).nextDialSeconds : null;
    const agentName = (slug?: string | null) => (slug && meta?.agents?.find(agent => agent.slug === slug)?.display_name) || slug || 'default';
    const scheduledCount = campaigns.filter(c => c.status === 'running').every(c => campaignSummaries[c.id])
        ? campaigns.filter(c => c.status === 'running' && !campaignSummaries[c.id].pace.in_window_now && campaignSummaries[c.id].pace.next_window_starts_at).length : null;
    const countStatus = (status: CampaignStatus) => campaigns.filter(campaign => campaign.status === status).length;
    const draftCount = countStatus('draft');
    const queuePercent = globalSummary && globalSummary.leads_total > 0 ? Math.round(globalSummary.done / globalSummary.leads_total * 100) : 0;
    const projectedFinish = globalSummary && globalSummary.pace_per_hour > 0 ? formatServerMoment(serverNow.getTime() + (globalSummary.pending + globalSummary.leased) / globalSummary.pace_per_hour * 3600000) : null;
    const dialingCount = globalSummary?.campaigns_active;
    const refreshAll = async () => {
        if (schedulingMode === 'vicidial') { setVicidialRefresh(n => n + 1); return; }
        await refreshCampaigns();
        if (selectedCampaignId) await refreshCampaignDetails(selectedCampaignId);
    };
    const schedulingTabs = <TabStrip label="Call scheduling mode" tabs={[
        { id: 'campaigns', label: 'AVA campaigns' },
        { id: 'vicidial', label: 'VICIdial remote agents' },
    ]} />;
    const header = <>
        <PageHeader
            title="Call scheduling"
            actions={<div aria-label="Scheduling actions" className="flex items-center gap-2">
                <Button variant="secondary" onClick={() => void refreshAll()}><RefreshCw aria-hidden="true" className="h-4 w-4" />Refresh</Button>
                {schedulingMode === 'campaigns' && <Button onClick={openCreate}><Plus aria-hidden="true" className="h-4 w-4" />New campaign</Button>}
            </div>}
            readiness={{
                label: dialingCount == null ? 'Campaigns unavailable' : `${dialingCount} ${dialingCount === 1 ? 'campaign' : 'campaigns'} dialing`,
                ready: dialingCount == null ? undefined : dialingCount > 0,
                facts: [
                    `Server time ${formatServerClock(serverNow, serverTz)} · ${serverTz}`,
                    `Next dial ${nextDialSeconds === null ? 'unavailable' : `in ${nextDialSeconds} s`}`,
                ],
            }}
        />
        {schedulingTabs}
    </>;
    const schedulingCards = <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <SummaryCard title="Campaigns" meta="Now" footnote={!globalSummary ? 'Next window unavailable' : globalSummary.next_window_starts_at ? `Next window opens ${formatServerMoment(globalSummary.next_window_starts_at)}` : 'No future window opening reported'}>
            <Figure className="mt-3" inline size="lg" value={globalSummary?.campaigns_active ?? '—'} caption="Dialing" />
            <div className={`mt-3 grid gap-3 ${draftCount > 0 ? 'grid-cols-4' : 'grid-cols-3'}`}>
                <Figure size="sm" value={scheduledCount ?? '—'} caption="Scheduled" />
                {draftCount > 0 && <Figure size="sm" value={draftCount} caption="Draft" />}
                <Figure size="sm" value={countStatus('paused')} caption="Paused" />
                <Figure size="sm" value={<span className="text-muted-foreground">{countStatus('completed')}</span>} caption="Completed" />
            </div>
        </SummaryCard>
        <SummaryCard title="Queue" meta="All dialing campaigns" footnote={`${globalSummary?.leased ?? '—'} leased · ${projectedFinish ? `At the current pace the queue empties by ${projectedFinish}` : 'Projected finish unavailable'}`}>
            <div className="mt-3 grid grid-cols-2 gap-3">
                <Figure value={globalSummary?.pending ?? '—'} caption="Pending" />
                <Figure value={globalSummary?.in_call ?? '—'} caption="In call / dialing" />
            </div>
            {globalSummary
                ? <div className="mt-3"><ShareBar ariaLabel="Queue progress" value={globalSummary.done} max={globalSummary.leads_total} label={`${globalSummary.done} of ${globalSummary.leads_total} leads done`} valueLabel={`${queuePercent}%`} /></div>
                : <p className="mt-3 text-xs text-muted-foreground">Queue summary unavailable.</p>}
        </SummaryCard>
        <SummaryCard title="Outcomes" meta="Today" footnote="Click a pill to filter the lead list">
            <div className="mt-3 grid grid-cols-3 gap-3">
                <Figure value={globalSummary?.today.reached ?? '—'} caption="Human answered" />
                <Figure value={globalSummary?.today.voicemail ?? '—'} caption="Voicemail" />
                <Figure value={globalSummary?.today.dialed ?? '—'} caption="Attempts" />
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
                {([['No answer', ['no_answer'], 'neutral'], ['Busy', ['busy'], 'neutral'], ['Failed', ['error', 'no_answer', 'busy', 'congestion', 'chanunavail', 'canceled'], 'failed']] as const).map(([label, outcomes, tone]) => (
                    <StatusBadge key={label} tone={tone} onClick={() => applyOutcomeFilter(outcomes)}>{label}</StatusBadge>
                ))}
            </div>
        </SummaryCard>
        <SummaryCard title="Needs attention" meta={globalSummary ? <span className={globalSummary.attention > 0 ? 'text-brand-text' : undefined}>{globalSummary.attention} {globalSummary.attention === 1 ? 'Lead' : 'Leads'}</span> : undefined}>
            <div className="mt-3 grid grid-cols-3 gap-3">
                <Figure value={globalSummary?.attention_by_category.consent_declined ?? '—'} caption="Consent declined" />
                <Figure value={globalSummary?.attention_by_category.dial_error ?? '—'} caption="Dial errors" />
                <Figure value={globalSummary?.attention_by_category.unreachable ?? '—'} caption="Unreachable" />
            </div>
            <button type="button" className="mt-auto self-start pt-3 text-left text-xs text-brand-text hover:underline" onClick={showAttentionLeads}>Show these leads →</button>
        </SummaryCard>
    </div>;

    const leadDetails = leads.find(lead => lead.id === leadDetailsId);

    if (loading) {
        return (
            <div className="p-6">
                <div className="flex items-center gap-2 text-muted-foreground">
                    <RefreshCw className="w-4 h-4 animate-spin" />
                    Loading call scheduling…
                </div>
            </div>
        );
    }

    if (schedulingMode === 'vicidial') {
        return (
            <div className="p-6 space-y-6 tabular-nums">
                {header}
                <VicidialRemoteAgentsTab refreshToken={vicidialRefresh} />
            </div>
        );
    }

    return (
        <div className="p-6 space-y-6 tabular-nums">
            <datalist id="aava-iana-timezones">
                {ianaTimezones.map(tz => (
                    <option key={tz} value={tz} />
                ))}
            </datalist>

            {header}
            {schedulingCards}

            {lastLeadImport && ((lastLeadImport.rejected || 0) > 0 || (lastLeadImport.warnings?.length || 0) > 0) && (
                <div className="rounded-lg border border-border bg-card p-3 text-sm">
                    <div className="flex items-center justify-between gap-3">
                        <div className="font-medium">CSV import details</div>
                        <button className="text-muted-foreground hover:text-foreground" onClick={() => setLastLeadImport(null)}>
                            ×
                        </button>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                        <span>Accepted: <span className="font-mono text-foreground">{lastLeadImport.accepted}</span></span>
                        <span>Duplicates: <span className="font-mono text-foreground">{lastLeadImport.duplicates}</span></span>
                        <span>Rejected: <span className="font-mono text-foreground">{lastLeadImport.rejected}</span></span>
                        <span>Warnings: <span className="font-mono text-foreground">{lastLeadImport.warnings?.length || 0}</span></span>
                        {lastLeadImport.rejected > 0 && lastLeadImport.error_csv && (
                            <button
                                className="inline-flex items-center gap-1 rounded-md border border-border bg-muted/30 px-2 py-1 text-xs hover:bg-muted/50"
                                onClick={downloadImportErrorCsv}
                            >
                                Download error CSV
                            </button>
                        )}
                    </div>
                    {lastLeadImport.warnings && lastLeadImport.warnings.length > 0 && (
                        <div className="mt-3">
                            <div className="text-xs font-semibold text-muted-foreground">Warnings (first {lastLeadImport.warnings.length})</div>
                            <div className="mt-1 max-h-44 overflow-auto rounded-md border border-border bg-muted/20">
                                <table className="w-full text-xs">
                                    <thead className="sticky top-0 bg-muted/40 text-muted-foreground">
                                        <tr>
                                            <th className="px-2 py-1 text-left">Row</th>
                                            <th className="px-2 py-1 text-left">Phone</th>
                                            <th className="px-2 py-1 text-left">Reason</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {lastLeadImport.warnings.map((w, i) => (
                                            <tr key={i} className="border-t border-border/60">
                                                <td className="px-2 py-1 font-mono">{w.row_number}</td>
                                                <td className="px-2 py-1 font-mono">{w.phone_number}</td>
                                                <td className="px-2 py-1">{w.warning_reason || '-'}</td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                            {lastLeadImport.warnings_truncated && (
                                <div className="mt-1 text-xs text-muted-foreground">Warnings truncated. Fix CSV and re-import to see more.</div>
                            )}
                        </div>
                    )}
                    {lastLeadImport.errors && lastLeadImport.errors.length > 0 && (
                        <div className="mt-3">
                            <div className="text-xs font-semibold text-muted-foreground">Errors (first {lastLeadImport.errors.length})</div>
                            <div className="mt-1 max-h-44 overflow-auto rounded-md border border-border bg-muted/20">
                                <table className="w-full text-xs">
                                    <thead className="sticky top-0 bg-muted/40 text-muted-foreground">
                                        <tr>
                                            <th className="px-2 py-1 text-left">Row</th>
                                            <th className="px-2 py-1 text-left">Phone</th>
                                            <th className="px-2 py-1 text-left">Reason</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {lastLeadImport.errors.map((e, i) => (
                                            <tr key={i} className="border-t border-border/60">
                                                <td className="px-2 py-1 font-mono">{e.row_number}</td>
                                                <td className="px-2 py-1 font-mono">{e.phone_number}</td>
                                                <td className="px-2 py-1">{e.error_reason || '-'}</td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                            {lastLeadImport.error_csv_truncated && (
                                <div className="mt-1 text-xs text-muted-foreground">
                                    Errors truncated. Fix the CSV and re-import to see additional rows.
                                </div>
                            )}
                        </div>
                    )}
                </div>
            )
            }

            {error && <div className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-600">{error}</div>}

            <div className="grid grid-cols-1 gap-6 lg:grid-cols-[360px_minmax(0,1fr)]">
                <section aria-label="Campaign list" className="rounded-xl border bg-card p-3">
                    <div className="mb-2 flex items-center justify-between gap-2">
                        <h2 className="text-sm font-medium">Campaigns</h2>
                        <div className="flex items-center gap-2 text-xs text-muted-foreground tabular-nums">
                            <span>{campaigns.filter(c => c.status !== 'archived').length} active</span>
                            <span aria-hidden="true">·</span>
                            <label className="flex cursor-pointer items-center gap-1 text-brand-text">
                                <Toggle role="checkbox" checked={showArchived} onChange={e => setShowArchived(e.target.checked)} />
                                Show archived
                            </label>
                        </div>
                    </div>
                    <div className="max-h-[520px] overflow-auto">
                        {campaigns.length === 0 ? (
                            <div className="py-6 text-center text-sm text-muted-foreground">No campaigns yet.</div>
                        ) : (
                            <div className="space-y-2">
                                {campaigns.map(c => {
                                    const status = campaignStatusBadge(c, campaignSummaries[c.id]);
                                    return (
                                        <button
                                            key={c.id}
                                            type="button"
                                            onClick={() => {
                                                setSelectedCampaignId(c.id);
                                                setLeadPage(1);
                                            }}
                                            className={`w-full rounded-lg border p-3 text-left transition-colors hover:bg-muted/40 ${selectedCampaignId === c.id ? 'border-primary/40 bg-primary/5' : 'border-border'}`}
                                        >
                                            <div className="flex items-center justify-between gap-2">
                                                <div className="truncate font-medium">{c.name}</div>
                                                <StatusBadge tone={status.tone}>{status.label}</StatusBadge>
                                            </div>
                                            <div className="mt-1 truncate text-xs text-muted-foreground tabular-nums">
                                                {agentName(c.default_context)} · {c.daily_window_start_local}–{c.daily_window_end_local} {c.timezone} · {campaignSummaries[c.id]?.totals.pending ?? '—'} pending
                                            </div>
                                        </button>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                </section>

                <section aria-label="Selected campaign" className="rounded-xl border bg-card p-4">
                    {!selectedCampaign ? (
                        <div className="py-10 text-center text-sm text-muted-foreground">Select a campaign to view details.</div>
                    ) : (
                        <>
                            <div className="flex flex-col items-start justify-between gap-4 sm:flex-row">
                                <div className="min-w-0">
                                    <div className="flex items-center gap-2">
                                        <h2 className="text-lg font-semibold">{selectedCampaign.name}</h2>
                                        <StatusBadge tone={campaignStatusBadge(selectedCampaign, selectedSummary).tone}>{campaignStatusBadge(selectedCampaign, selectedSummary).label}</StatusBadge>
                                    </div>
                                    <p className="mt-1 text-xs text-muted-foreground tabular-nums">
                                        Default agent {agentName(selectedCampaign.default_context)} · window {selectedCampaign.daily_window_start_local}–{selectedCampaign.daily_window_end_local} {selectedCampaign.timezone} · {selectedCampaign.max_concurrent} {selectedCampaign.max_concurrent === 1 ? 'line' : 'lines'} at a time · {selectedCampaign.min_interval_seconds_between_calls} s between calls
                                    </p>
                                    <p className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground tabular-nums" aria-label="Campaign clock">
                                        {windowInfo ? <>Now <span className="inline-block min-w-[5ch] text-foreground">{windowInfo.nowLocal}</span> {selectedTz} · {windowInfo.within ? <span className="text-success">within window</span> : <span className="text-warning">outside window</span>}</> : <>Campaign time unavailable</>}
                                        <span aria-hidden="true">·</span>
                                        <span aria-label="Campaign readiness" className="inline-flex items-center gap-1">
                                            {!stats ? <><Clock aria-hidden="true" className="h-3.5 w-3.5" /> Readiness unknown</>
                                                : statusInfo?.within === false ? <span className="text-warning">Outside window</span>
                                                : statusInfo?.missing.length ? <span className="text-warning">Needs attention</span>
                                                : <span className="text-success">Ready</span>}
                                        </span>
                                    </p>
                                    {statusInfo?.missing?.length ? (
                                        <ul className="mt-1 space-y-0.5 text-xs text-warning">
                                            {statusInfo.missing.map(m => <li key={m} className="flex items-center gap-1"><AlertTriangle aria-hidden="true" className="h-3 w-3" />{m}</li>)}
                                        </ul>
                                    ) : null}
                                </div>
                                <div className="flex flex-wrap items-center justify-end gap-2">
                                    {selectedCampaign.status !== 'running' ? (
                                        <Button
                                            disabled={!stats || (stats.lead_states?.pending || 0) <= 0}
                                            title={!stats ? 'Campaign statistics are not available yet.' : (stats.lead_states?.pending || 0) <= 0 ? 'No pending leads to dial. Retry or restore leads first.' : ''}
                                            onClick={() => setStatus(selectedCampaign.id, 'running')}
                                        >
                                            <Play aria-hidden="true" className="h-4 w-4" /> Start
                                        </Button>
                                    ) : (
                                        <>
                                            <Button variant="secondary" onClick={() => setStatus(selectedCampaign.id, 'paused')}>
                                                <Pause aria-hidden="true" className="h-4 w-4" /> Pause
                                            </Button>
                                            <Button variant="secondary" onClick={async () => {
                                                const cancelPending = window.confirm(
                                                    'Stop campaign and cancel all remaining pending leads?\n\nOK = Stop + cancel pending (non-resumable)\nCancel = Stop only (resumable)'
                                                );
                                                await setStatus(selectedCampaign.id, 'stopped', cancelPending);
                                            }}>
                                                <Square aria-hidden="true" className="h-4 w-4" /> Stop
                                            </Button>
                                        </>
                                    )}
                                    <Button variant="secondary" onClick={openEdit}><Pencil aria-hidden="true" className="h-4 w-4" /> Edit</Button>
                                    <Button variant="secondary" onClick={() => cloneCampaign(selectedCampaign.id)}><Copy aria-hidden="true" className="h-4 w-4" /> Clone</Button>
                                    {selectedCampaign.status !== 'archived' && (
                                        <Button variant="secondary" onClick={() => archiveCampaign(selectedCampaign.id)}><Ban aria-hidden="true" className="h-4 w-4" /> Archive</Button>
                                    )}
                                    <OverflowMenu label={`More actions for ${selectedCampaign.name}`}>
                                        <button
                                            type="button"
                                            className="flex w-full items-center gap-2 rounded px-3 py-1.5 text-left text-sm text-danger hover:bg-muted disabled:opacity-50"
                                            disabled={selectedCampaign.status === 'running'}
                                            title={selectedCampaign.status === 'running' ? 'Pause or stop the campaign to delete it' : undefined}
                                            onClick={async () => {
                                                const confirmed = await confirm({
                                                    title: 'Delete campaign?',
                                                    description: 'Permanently delete this campaign and all leads/attempts? This cannot be undone.',
                                                    confirmText: 'Delete',
                                                    variant: 'destructive'
                                                });
                                                if (!confirmed) return;
                                                deleteCampaign(selectedCampaign.id);
                                            }}
                                        >
                                            <Trash2 aria-hidden="true" className="h-4 w-4" /> Delete
                                        </button>
                                    </OverflowMenu>
                                </div>
                            </div>

                            <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-4">
                                <Figure className="rounded-lg border p-3" size="sm" value={stats ? stats.lead_states?.pending || 0 : '—'} caption={`Pending · ${stats ? stats.lead_states?.leased || 0 : '—'} leased`} />
                                <Figure className="rounded-lg border p-3" size="sm" value={stats ? `${stats.lead_states?.dialing || 0} · ${stats.lead_states?.in_progress || 0}` : '—'} caption="Dialing · in call" />
                                <Figure className="rounded-lg border p-3" size="sm" value={stats ? `${stats.attempt_outcomes?.answered_human || 0} / ${stats.attempt_outcomes?.voicemail_dropped || 0}` : '—'} caption={`Human / voicemail · ${stats ? stats.attempt_outcomes?.error || 0 : '—'} errors`} />
                                <Figure className="rounded-lg border p-3" size="sm" value={selectedSummary ? <span className={selectedSummary.attention.total > 0 ? 'text-brand-text' : undefined}>{selectedSummary.attention.total}</span> : '—'} caption="Need attention" />
                            </div>
                            {selectedSummary && <div className="mt-4">
                                <ShareBar ariaLabel="Selected campaign progress" value={selectedSummary.totals.done} max={selectedSummary.totals.leads_total}
                                    label={`${selectedSummary.totals.done} of ${selectedSummary.totals.leads_total} leads done`}
                                    valueLabel={`Voicemail drop ${selectedVoicemailEnabled ? 'on' : 'off'} · consent gate ${selectedConsentEnabled ? 'on' : 'off'}`} />
                            </div>}
                            {!selectedSummary && <p className="mt-4 text-xs text-muted-foreground">Voicemail drop {selectedVoicemailEnabled ? 'on' : 'off'} · consent gate {selectedConsentEnabled ? 'on' : 'off'}</p>}
                        </>
                    )}
                </section>

                <section aria-label="Leads" className="min-w-0 rounded-xl border bg-card lg:col-span-2">
                    <div className="flex min-w-0 items-center gap-2 border-b p-3">
                        <div className="relative min-w-0 flex-1">
                            <Search aria-hidden="true" className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                            <TextInput
                                aria-label="Search campaign leads"
                                value={leadQuery}
                                onChange={e => {
                                    setLeadQuery(e.target.value);
                                    setLeadPage(1);
                                }}
                                placeholder="Search name or number…"
                                className="h-9 py-1.5 pl-9"
                            />
                        </div>
                        <Select
                            aria-label="Lead state filter"
                            className="h-9 w-auto py-1.5"
                            value={attentionOnly ? '__attention' : leadStateFilter}
                            onChange={e => {
                                const value = e.target.value;
                                setAttentionOnly(value === '__attention');
                                setLeadStateFilter(value === '__attention' ? '' : value);
                                setLeadPage(1);
                            }}
                        >
                            <option value="">State · All</option>
                            {LEAD_STATES.map(state => <option key={state} value={state}>{leadStateLabel(state)}</option>)}
                            <option value="__attention">Needs attention</option>
                        </Select>
                        <Select aria-label="Lead outcome filter" className="h-9 w-auto py-1.5" value={leadOutcomes.length === 1 ? leadOutcomes[0] : leadOutcomes.length ? '__multiple' : ''} onChange={event => { setLeadOutcomes(event.target.value ? [event.target.value] : []); setLeadPage(1); }}>
                            <option value="">Outcome · All</option>
                            {leadOutcomes.length > 1 && <option value="__multiple">Outcome · Multiple failed</option>}
                            {OUTCOME_OPTIONS.map(outcome => <option key={outcome} value={outcome}>{leadOutcomeLabel(outcome)}</option>)}
                        </Select>
                        {selectedCampaign && (
                            <Button variant="secondary" className="h-9 shrink-0 py-1.5" onClick={() => {
                                setCampaignModalMode('edit');
                                setCampaignModalStep('leads');
                                setShowCampaignModal(true);
                            }}>
                                <Upload aria-hidden="true" className="h-4 w-4" /> Import leads
                            </Button>
                        )}
                        {selectedCampaign && <Button variant="secondary" className="h-9 shrink-0 py-1.5" onClick={() => void exportLeads()} disabled={exportingView === leadView || leadsLoading || Boolean(leadError)}><FileDown aria-hidden="true" className="h-4 w-4" />{exportingView === leadView ? 'Exporting…' : 'Export'}</Button>}
                    </div>

                    {leadError && (
                        <div role="alert" className="m-3 rounded-lg border border-destructive/30 p-3 text-sm">
                            Unable to load campaign leads and statistics: {leadError}
                            <button className="ml-3 underline" onClick={() => {
                                if (selectedCampaignId) void refreshCampaignDetails(selectedCampaignId);
                            }}>Retry campaign details</button>
                        </div>
                    )}
                    {leadsLoading && <p role="status" className="p-3 text-sm text-muted-foreground">Loading campaign leads and statistics…</p>}
                    <div className="overflow-x-auto">
                        <table className="w-full min-w-[850px] border-collapse text-sm">
                            <thead>
                                <tr>
                                    {['Lead', 'State', 'Agent', 'Attempts', 'Last attempt', 'Actions'].map(header => (
                                        <th key={header} scope="col" className={`border-b px-3 py-2 text-xs font-medium uppercase tracking-wide text-muted-foreground ${header === 'Actions' ? 'text-right' : 'text-left'}`}>{header}</th>
                                    ))}
                                </tr>
                            </thead>
                            <tbody>
                                {leads.map(l => {
                                    const effectiveAgent = (l.last_context || l.context_override || selectedCampaign?.default_context || 'default') as string;
                                    const outcome = l.last_outcome_attempt || l.last_outcome || '';
                                    const canDelete = Boolean(selectedCampaign && selectedCampaign.status !== 'running');
                                    const needsAttention = isAttentionLead(l);
                                    const isIgnored = l.state === 'canceled';
                                    const state = leadStateBadge(l, needsAttention);
                                    return (
                                        <tr key={l.id} className="border-b last:border-b-0">
                                            <td className="px-3 py-2"><div>{l.name || '—'}</div><div className="text-xs text-muted-foreground tabular-nums">{l.phone_number}</div></td>
                                            <td className="px-3 py-2"><StatusBadge tone={state.tone}>{state.label}</StatusBadge></td>
                                            <td className="px-3 py-2">{agentName(effectiveAgent)}</td>
                                            <td className="px-3 py-2 tabular-nums">{l.attempt_count}</td>
                                            <td className="px-3 py-2">
                                                <div className="flex flex-wrap items-center gap-1.5 tabular-nums">
                                                    <span>{renderLeadTime(l.last_started_at_utc || l.last_attempt_at_utc)}</span>
                                                    {l.last_duration_seconds != null && <span className="text-muted-foreground">· {renderDuration(l.last_duration_seconds)}</span>}
                                                    {outcome && <StatusBadge tone={leadOutcomeTone(outcome)}>{leadOutcomeLabel(outcome)}</StatusBadge>}
                                                </div>
                                            </td>
                                            <td className="whitespace-nowrap px-3 py-2">
                                                <div className="flex items-center justify-end gap-1">
                                                    <button type="button" className={rowButton} onClick={() => setLeadDetailsId(l.id)}>Details</button>
                                                    <button
                                                        type="button"
                                                        className={rowButton}
                                                        onClick={() => {
                                                            setRecycleLeadRow(l);
                                                            setRecycleMode('redial');
                                                        }}
                                                        title={isIgnored && !needsAttention ? 'Restore lead' : 'Retry lead'}
                                                    >
                                                        <RotateCcw aria-hidden="true" className="h-3 w-3" /> {isIgnored && !needsAttention ? 'Restore' : 'Retry'}
                                                    </button>
                                                    <button
                                                        type="button"
                                                        className={rowButton}
                                                        onClick={() => ignoreLead(l.id)}
                                                        disabled={isIgnored}
                                                        title="Ignore lead (canceled, reversible)"
                                                    >
                                                        <Ban aria-hidden="true" className="h-3 w-3" /> {isIgnored ? 'Ignored' : 'Ignore'}
                                                    </button>
                                                    <OverflowMenu label={`More actions for ${l.name || l.phone_number}`}>
                                                        <button
                                                            type="button"
                                                            className="flex w-full items-center gap-2 rounded px-3 py-1.5 text-left text-sm text-danger hover:bg-muted disabled:opacity-50"
                                                            onClick={() => deleteLead(l.id)}
                                                            disabled={!canDelete}
                                                            title={canDelete ? 'Delete lead' : 'Pause/stop campaign to delete leads'}
                                                        >
                                                            <Trash2 aria-hidden="true" className="h-3.5 w-3.5" /> Delete
                                                        </button>
                                                    </OverflowMenu>
                                                </div>
                                            </td>
                                        </tr>
                                    );
                                })}
                                {leads.length === 0 && (
                                    <tr>
                                        <td colSpan={6} className="py-10 text-center text-sm text-muted-foreground">
                                            {leadsLoading ? 'Loading leads…' : leadError ? 'Campaign leads are unavailable.' : 'No leads yet. Use the campaign modal to import a CSV/Excel file or add a lead manually.'}
                                        </td>
                                    </tr>
                                )}
                            </tbody>
                        </table>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-3 border-t px-3 py-3 text-xs text-muted-foreground tabular-nums">
                        <span>
                            {visibleDetails
                                ? `Showing ${visibleDetails.total ? ((leadPage - 1) * LEAD_PAGE_SIZE + 1).toLocaleString() : 0}–${Math.min(leadPage * LEAD_PAGE_SIZE, visibleDetails.total ?? 0).toLocaleString()} of ${(visibleDetails.total ?? 0).toLocaleString()} leads${selectedCampaign ? ` · ${selectedCampaign.name}` : ''}`
                                : '— leads'}
                        </span>
                        <nav aria-label="Lead pages" className="flex items-center gap-1">
                            <button type="button" aria-label="Previous page" className={pagerButton} disabled={leadPage <= 1 || !selectedCampaignId} onClick={() => setLeadPage(p => Math.max(1, p - 1))}>‹</button>
                            {pageItems(leadPage, visibleDetails ? leadTotalPages : 1).map((item, index) => item === null
                                ? <span key={`gap-${index}`} aria-hidden="true" className="px-1">…</span>
                                : <button key={item} type="button" aria-label={`Page ${item}`} aria-current={item === leadPage ? 'page' : undefined} onClick={() => setLeadPage(item)}
                                    className={`${pagerButton} ${item === leadPage ? 'border-brand-text/40 bg-brand-muted text-brand-text' : ''}`}>{item}</button>)}
                            <button type="button" aria-label="Next page" className={pagerButton} disabled={leadPage >= leadTotalPages || !selectedCampaignId} onClick={() => setLeadPage(p => Math.min(leadTotalPages, p + 1))}>›</button>
                        </nav>
                        <span>Last updated · {selectedSummary?.generated_at ? formatAgo(selectedSummary.generated_at, serverNow.getTime() - serverOffsetMs) : 'unavailable'}</span>
                    </div>
                </section>
            </div>

            {leadDetails && <Modal isOpen title="Lead details" onClose={() => setLeadDetailsId(null)}>
                <dl className="grid grid-cols-2 gap-4 text-sm">
                    {[
                        ['Lead', leadDetails.name || '—'], ['Number', leadDetails.phone_number],
                        ['State', leadDetails.state], ['Provider', leadDetails.last_provider || '—'],
                        ['AMD result', [leadDetails.last_amd_status, leadDetails.last_amd_cause].filter(Boolean).join(' / ') || '—'],
                        ['Consent DTMF', leadDetails.last_consent_dtmf || '—'],
                        ['Last error', leadDetails.last_error_message || '—'],
                    ].map(([label, value]) => <div key={label}><dt className="text-muted-foreground">{label}</dt><dd className="break-words">{value}</dd></div>)}
                </dl>
                {leadDetails.last_call_history_call_id && <button className="mt-4 inline-flex items-center gap-2 rounded-md border px-3 py-2 text-sm hover:bg-muted" onClick={() => { const id = leadDetails.last_call_history_call_id; setLeadDetailsId(null); if (id) void openCallHistory(id); }}><ExternalLink className="h-4 w-4" /> Open Call History</button>}
            </Modal>}

            {/* Campaign modal */}
            {
                showCampaignModal && (
                    <Modal
                        isOpen={true}
                        title={campaignModalMode === 'create' ? 'Create Campaign' : 'Campaign Setup'}
                        onClose={() => {
                            setShowCampaignModal(false);
                            setCampaignModalStep('settings');
                            setDialplanNeedsReview(false);
                            setPendingImportFile(null);
                            setPendingVoicemailFile(null);
                            setPendingConsentFile(null);
                        }}
                        footer={
                            <>
                                <button
                                    className="px-3 py-2 rounded-lg border hover:bg-muted text-sm"
                                    onClick={() => {
                                        setShowCampaignModal(false);
                                        setCampaignModalStep('settings');
                                        setDialplanNeedsReview(false);
                                        setPendingImportFile(null);
                                        setPendingVoicemailFile(null);
                                        setPendingConsentFile(null);
                                    }}
                                >
                                    Close
                                </button>
                                {campaignModalMode === 'create' ? (
                                    <button
                                        className="px-3 py-2 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 text-sm disabled:opacity-50"
                                        onClick={createCampaign}
                                        disabled={!createForm.name.trim() || !modalTimezoneValid}
                                    >
                                        Create
                                    </button>
                                ) : (
                                    <button
                                        className="px-3 py-2 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 text-sm disabled:opacity-50"
                                        onClick={saveEdit}
                                        disabled={!modalTimezoneValid}
                                    >
                                        Save
                                    </button>
                                )}
                            </>
                        }
                        size="xl"
                    >
                        <div className="space-y-4">
                            <div className="flex items-center justify-between text-xs text-muted-foreground">
                                <span className="inline-flex items-center gap-1">
                                    <Clock className="w-3 h-3" /> Server now:{' '}
                                    <span className="font-mono text-foreground">{formatClock(serverNow, serverTz)}</span> <span className="font-mono">{serverTz}</span>
                                </span>
                                <span className="inline-flex items-center gap-1">
                                    <Clock className="w-3 h-3" /> Campaign now:{' '}
                                    <span className="font-mono text-foreground">
                                        {formatClock(serverNow, (campaignModalMode === 'create' ? createForm.timezone : editForm.timezone) || 'UTC')}
                                    </span>{' '}
                                    <span className="font-mono">{(campaignModalMode === 'create' ? createForm.timezone : editForm.timezone) || 'UTC'}</span>
                                </span>
                            </div>

                            <div className="flex items-center gap-2">
                                <button
                                    className={`px-3 py-1 rounded border text-sm ${campaignModalStep === 'settings' ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'
                                        }`}
                                    onClick={() => setCampaignModalStep('settings')}
                                >
                                    Settings
                                </button>
                                <button
                                    className={`px-3 py-1 rounded border text-sm ${campaignModalStep === 'leads' ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'
                                        }`}
                                    onClick={() => setCampaignModalStep('leads')}
                                >
                                    Leads
                                </button>
                                <button
                                    className={`px-3 py-1 rounded border text-sm ${campaignModalStep === 'recordings' ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'
                                        }`}
                                    onClick={() => setCampaignModalStep('recordings')}
                                >
                                    Recordings
                                </button>
                                <button
                                    className={`px-3 py-1 rounded border text-sm ${campaignModalStep === 'setup' ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'
                                        }`}
                                    onClick={() => setCampaignModalStep('setup')}
                                >
                                    Setup Guide
                                </button>
                                <button
                                    className={`px-3 py-1 rounded border text-sm ${campaignModalStep === 'advanced' ? 'bg-primary text-primary-foreground' : 'hover:bg-muted'
                                        }`}
                                    onClick={() => setCampaignModalStep('advanced')}
                                >
                                    Advanced (AMD)
                                </button>
                            </div>

                            {dialplanNeedsReview && (
                                <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
                                    Consent/voicemail settings changed in this modal. Review the updated dialplan in the “Setup Guide” tab and reload Asterisk dialplan if needed.
                                </div>
                            )}

                            {campaignModalStep === 'settings' ? (
                                <div className="space-y-3">
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                                        <div>
                                            <Field label="Name" help="Friendly name shown in the scheduling UI.">
                                                <TextInput
                                                    value={campaignModalMode === 'create' ? createForm.name : editForm.name}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, name: e.target.value }))
                                                            : setEditForm(p => ({ ...p, name: e.target.value }))
                                                    }
                                                    className="mt-1"
                                                />
                                            </Field>
                                        </div>
                                        <div>
                                            <Field label="Timezone" help="IANA timezone used for daily window scheduling and campaign-local timestamps (e.g., America/Phoenix).">
                                                <TextInput
                                                    list="aava-iana-timezones"
                                                    value={campaignModalMode === 'create' ? createForm.timezone : editForm.timezone}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, timezone: e.target.value }))
                                                            : setEditForm(p => ({ ...p, timezone: e.target.value }))
                                                    }
                                                    className="mt-1 font-mono"
                                                />
                                            </Field>
                                            {!modalTimezoneValid && (
                                                <div className="mt-1 text-xs text-yellow-700 flex items-center gap-1">
                                                    <AlertTriangle className="w-3 h-3" /> Invalid timezone; use an IANA timezone (e.g., America/Phoenix).
                                                </div>
                                            )}
                                        </div>
                                        <div>
                                            <Field label="Daily Window Start (local)" help="Daily start time in the campaign timezone. If end is earlier than start, the window crosses midnight.">
                                                <TextInput
                                                    type="time"
                                                    value={campaignModalMode === 'create' ? createForm.daily_window_start_local : editForm.daily_window_start_local}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, daily_window_start_local: e.target.value }))
                                                            : setEditForm(p => ({ ...p, daily_window_start_local: e.target.value }))
                                                    }
                                                    className="mt-1"
                                                />
                                            </Field>
                                        </div>
                                        <div>
                                            <Field label="Daily Window End (local)" help="Daily end time in the campaign timezone. If end is earlier than start, the window crosses midnight.">
                                                <TextInput
                                                    type="time"
                                                    value={campaignModalMode === 'create' ? createForm.daily_window_end_local : editForm.daily_window_end_local}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, daily_window_end_local: e.target.value }))
                                                            : setEditForm(p => ({ ...p, daily_window_end_local: e.target.value }))
                                                    }
                                                    className="mt-1"
                                                />
                                            </Field>
                                            {(() => {
                                                const s = campaignModalMode === 'create' ? createForm.daily_window_start_local : editForm.daily_window_start_local;
                                                const e = campaignModalMode === 'create' ? createForm.daily_window_end_local : editForm.daily_window_end_local;
                                                const crosses = Boolean(s && e && e < s);
                                                return crosses ? (
                                                    <div className="mt-1 text-xs text-yellow-700 flex items-center gap-1">
                                                        <AlertTriangle className="w-3 h-3" /> Crosses midnight
                                                    </div>
                                                ) : null;
                                            })()}
                                        </div>
                                        <div>
                                            <Field label="Max Concurrent" help="Maximum simultaneous outbound calls for this campaign (MVP supports 1–5).">
                                                <TextInput
                                                    type="number"
                                                    min={1}
                                                    max={5}
                                                    value={campaignModalMode === 'create' ? createForm.max_concurrent : editForm.max_concurrent}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, max_concurrent: Number(e.target.value) || 1 }))
                                                            : setEditForm(p => ({ ...p, max_concurrent: Number(e.target.value) || 1 }))
                                                    }
                                                    className="mt-1"
                                                />
                                            </Field>
                                        </div>
                                        <div>
                                            <Field label="Min Interval Between Calls (sec)" help="Minimum delay between starting new calls (helps rate-limit trunk load).">
                                                <TextInput
                                                    type="number"
                                                    min={0}
                                                    value={
                                                        campaignModalMode === 'create'
                                                            ? createForm.min_interval_seconds_between_calls
                                                            : editForm.min_interval_seconds_between_calls
                                                    }
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, min_interval_seconds_between_calls: Number(e.target.value) || 0 }))
                                                            : setEditForm(p => ({ ...p, min_interval_seconds_between_calls: Number(e.target.value) || 0 }))
                                                    }
                                                    className="mt-1"
                                                />
                                            </Field>
                                        </div>
                                        <div className="md:col-span-2">
                                            <Field label="Default Agent" help="Default active Agent slug for leads that do not provide an agent override.">
                                                <TextInput
                                                    list="outbound-agent-options"
                                                    value={campaignModalMode === 'create' ? createForm.default_context : editForm.default_context}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => ({ ...p, default_context: e.target.value }))
                                                            : setEditForm(p => ({ ...p, default_context: e.target.value }))
                                                    }
                                                    className="mt-1 font-mono"
                                                />
                                            </Field>
                                            <datalist id="outbound-agent-options">
                                                {(meta?.agents || []).map(agent => (
                                                    <option key={agent.slug} value={agent.slug}>{agent.display_name || agent.slug}</option>
                                                ))}
                                            </datalist>
                                        </div>
                                    </div>

                                    <div className="border rounded-lg p-3 space-y-2">
                                        <div className="font-medium text-sm">Features</div>
                                        <FormLabel
                                            tooltip="When enabled, a voicemail recording is required before Start. When disabled, MACHINE/NOTSURE results hang up without playback and are recorded as machine_detected."
                                            className="mb-0"
                                        >
                                            <span className="flex items-center gap-2 text-sm">
                                                <Toggle
                                                    role="checkbox"
                                                    checked={
                                                        Boolean(
                                                            campaignModalMode === 'create' ? createForm.voicemail_drop_enabled : editForm.voicemail_drop_enabled
                                                        )
                                                    }
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => {
                                                                setDialplanNeedsReview(true);
                                                                const enabled = e.target.checked;
                                                                const next: any = { ...p, voicemail_drop_enabled: enabled };
                                                                if (enabled && !(String(next.voicemail_drop_media_uri || '').trim())) {
                                                                    next.voicemail_drop_media_uri = DEFAULT_VOICEMAIL_MEDIA_URI;
                                                                }
                                                                return next;
                                                            })
                                                            : setEditForm(p => {
                                                                setDialplanNeedsReview(true);
                                                                const enabled = e.target.checked;
                                                                const next: any = { ...p, voicemail_drop_enabled: enabled };
                                                                if (enabled && !(String(next.voicemail_drop_media_uri || '').trim())) {
                                                                    next.voicemail_drop_media_uri = DEFAULT_VOICEMAIL_MEDIA_URI;
                                                                }
                                                                return next;
                                                            })
                                                    }
                                                />
                                                Voicemail drop (AMD MACHINE/NOTSURE → leave voicemail recording)
                                            </span>
                                        </FormLabel>
                                        <FormLabel
                                            tooltip="When enabled, HUMAN results play a consent prompt and collect DTMF (1 accept / 2 deny) before connecting to AI."
                                            className="mb-0"
                                        >
                                            <span className="flex items-center gap-2 text-sm">
                                                <Toggle
                                                    role="checkbox"
                                                    checked={Boolean(campaignModalMode === 'create' ? createForm.consent_enabled : editForm.consent_enabled)}
                                                    onChange={e =>
                                                        campaignModalMode === 'create'
                                                            ? setCreateForm(p => {
                                                                setDialplanNeedsReview(true);
                                                                const enabled = e.target.checked;
                                                                const next: any = { ...p, consent_enabled: enabled };
                                                                if (enabled && !(String(next.consent_media_uri || '').trim())) {
                                                                    next.consent_media_uri = DEFAULT_CONSENT_MEDIA_URI;
                                                                }
                                                                return next;
                                                            })
                                                            : setEditForm(p => {
                                                                setDialplanNeedsReview(true);
                                                                const enabled = e.target.checked;
                                                                const next: any = { ...p, consent_enabled: enabled };
                                                                if (enabled && !(String(next.consent_media_uri || '').trim())) {
                                                                    next.consent_media_uri = DEFAULT_CONSENT_MEDIA_URI;
                                                                }
                                                                return next;
                                                            })
                                                    }
                                                />
                                                Consent gate (HUMAN → play consent prompt, DTMF 1 accept / 2 deny)
                                            </span>
                                        </FormLabel>
                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2">
                                            <div>
                                                <Field label="Consent timeout (sec)" help="How long to wait for DTMF after playing the consent prompt.">
                                                    <TextInput
                                                        type="number"
                                                        min={1}
                                                        max={30}
                                                        value={Number((campaignModalMode === 'create' ? createForm.consent_timeout_seconds : editForm.consent_timeout_seconds) || 5)}
                                                        onChange={e =>
                                                            campaignModalMode === 'create'
                                                                ? setCreateForm(p => ({ ...p, consent_timeout_seconds: Number(e.target.value) || 5 }))
                                                                : setEditForm(p => ({ ...p, consent_timeout_seconds: Number(e.target.value) || 5 }))
                                                        }
                                                        className="mt-1"
                                                    />
                                                </Field>
                                            </div>
                                        </div>
                                    </div>

                                </div>
                            ) : campaignModalStep === 'leads' ? (
                                <div className="space-y-4">
                                    <div className="border rounded-lg p-3 space-y-2">
                                        <FormLabel
                                            tooltip="Import CSV or Excel (.xlsx) leads. The first worksheet is used. Columns: name, phone_number (required), agent, timezone, caller_id, custom_vars (JSON)."
                                            className="mb-0"
                                        >
                                            Import leads
                                        </FormLabel>
                                        <div className="text-xs text-muted-foreground">
                                            Import a CSV or Excel <span className="font-mono">.xlsx</span> file. Excel imports use the first worksheet.
                                            Default behavior is <span className="font-mono">skip_existing</span>.
                                            {campaignModalMode === 'create' ? ' Choose a file now; it will import after Create.' : ''}
                                        </div>
                                        <div className="text-xs text-muted-foreground">
                                            Note: Use the active <span className="font-mono">agent</span> slug from the Agents page. If agent or{' '}
                                            <span className="font-mono">timezone</span> is missing/invalid, campaign defaults are used with a warning. The legacy{' '}
                                            <span className="font-mono">context</span> header remains accepted for compatibility.
                                        </div>
                                        <div className="flex items-center gap-2 flex-wrap">
                                            <button
                                                className="inline-flex items-center gap-2 px-3 py-2 rounded-lg border hover:bg-muted text-sm"
                                                onClick={downloadSampleCsv}
                                            >
                                                <FileDown className="w-4 h-4" /> Sample CSV
                                            </button>
                                            <TextInput
                                                type="file"
                                                accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                                                onChange={e => setPendingImportFile(e.target.files?.[0] || null)}
                                            />
                                            <button
                                                className="inline-flex items-center gap-2 px-3 py-2 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 text-sm disabled:opacity-50"
                                                disabled={!pendingImportFile || (campaignModalMode === 'edit' && !selectedCampaign)}
                                                onClick={async () => {
                                                    if (!pendingImportFile) return;
                                                    if (campaignModalMode === 'create') {
                                                        setNotice({ type: 'info', message: 'Lead file selected. It will import after campaign creation.' });
                                                        return;
                                                    }
                                                    if (!selectedCampaign) return;
                                                    await importLeads(selectedCampaign.id, pendingImportFile);
                                                    setPendingImportFile(null);
                                                }}
                                            >
                                                <Upload className="w-4 h-4" /> Import file (skip existing)
                                            </button>
                                        </div>
                                        {campaignModalMode === 'create' && pendingImportFile && (
                                            <div className="text-xs text-muted-foreground">
                                                Queued: <span className="font-mono">{pendingImportFile.name}</span>
                                            </div>
                                        )}
                                        {campaignModalMode === 'edit' && !selectedCampaign && (
                                            <div className="text-xs text-muted-foreground">Select a campaign to import leads.</div>
                                        )}
                                    </div>

                                    <div className="border rounded-lg p-3 space-y-3">
                                        <FormLabel
                                            tooltip="Add one lead without preparing a spreadsheet. Phone number is required; Agent and timezone default to the campaign."
                                            className="mb-0"
                                        >
                                            Add one lead manually
                                        </FormLabel>
                                        {campaignModalMode === 'create' ? (
                                            <div className="text-xs text-muted-foreground">
                                                Create the campaign first, then open Edit → Leads to add individual leads.
                                            </div>
                                        ) : (
                                            <>
                                                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                                                    <div>
                                                        <Field label="Name (optional)" help="A display name for this lead.">
                                                            <TextInput
                                                                value={manualLeadForm.name}
                                                                onChange={e => setManualLeadForm(p => ({ ...p, name: e.target.value }))}
                                                                className="mt-1 text-foreground"
                                                                placeholder="Alice Example"
                                                            />
                                                        </Field>
                                                    </div>
                                                    <div>
                                                        <Field label="Phone number" help="Destination number to dial for this lead.">
                                                            <TextInput
                                                                value={manualLeadForm.phone_number}
                                                                onChange={e => setManualLeadForm(p => ({ ...p, phone_number: e.target.value }))}
                                                                className="mt-1 text-foreground"
                                                                placeholder="+15551234567 or 2765"
                                                            />
                                                        </Field>
                                                    </div>
                                                    <div>
                                                        <Field label="Agent" help="Optional active agent override for this lead.">
                                                            <Select
                                                                value={manualLeadForm.agent || selectedCampaign?.default_context || defaultAgentSlug}
                                                                onChange={e => setManualLeadForm(p => ({ ...p, agent: e.target.value }))}
                                                                className="mt-1 text-foreground"
                                                            >
                                                                {(meta?.agents || []).map(agent => (
                                                                    <option key={agent.slug} value={agent.slug}>
                                                                        {agent.display_name} ({agent.slug})
                                                                    </option>
                                                                ))}
                                                                {!(meta?.agents || []).length && (
                                                                    <option value={selectedCampaign?.default_context || 'default'}>
                                                                        {selectedCampaign?.default_context || 'default'}
                                                                    </option>
                                                                )}
                                                            </Select>
                                                        </Field>
                                                    </div>
                                                    <div>
                                                        <Field label="Timezone" help="Optional lead timezone override.">
                                                            <TextInput
                                                                value={manualLeadForm.timezone}
                                                                onChange={e => setManualLeadForm(p => ({ ...p, timezone: e.target.value }))}
                                                                className="mt-1 text-foreground"
                                                                placeholder="America/Phoenix"
                                                                list="aava-iana-timezones"
                                                            />
                                                        </Field>
                                                    </div>
                                                    <div>
                                                        <Field label="Caller ID override (optional)" help="Optional caller ID for this outbound lead.">
                                                            <TextInput
                                                                value={manualLeadForm.caller_id}
                                                                onChange={e => setManualLeadForm(p => ({ ...p, caller_id: e.target.value }))}
                                                                className="mt-1 text-foreground"
                                                                placeholder="6789"
                                                            />
                                                        </Field>
                                                    </div>
                                                    <div>
                                                        <Field label="Custom variables (JSON)" help="JSON object of custom variables supplied to the agent for this lead.">
                                                            <TextArea
                                                                value={manualLeadForm.custom_vars}
                                                                onChange={e => setManualLeadForm(p => ({ ...p, custom_vars: e.target.value }))}
                                                                className="mt-1 text-foreground font-mono"
                                                                rows={2}
                                                                placeholder='{"account_id":"A-1002"}'
                                                            />
                                                        </Field>
                                                    </div>
                                                </div>
                                                <button
                                                    type="button"
                                                    className="inline-flex items-center gap-2 px-3 py-2 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 text-sm disabled:opacity-50"
                                                    disabled={!manualLeadForm.phone_number.trim() || !selectedCampaign}
                                                    onClick={addManualLead}
                                                >
                                                    <Plus className="w-4 h-4" /> Add lead
                                                </button>
                                            </>
                                        )}
                                    </div>
                                </div>
                            ) : campaignModalStep === 'recordings' ? (
                                <div className="space-y-4">
                                    <div className="border rounded-lg p-3 space-y-3">
                                        <FormLabel
                                            tooltip="Recording used by the consent gate (played after HUMAN detection)."
                                            className="mb-0"
                                        >
                                            Consent prompt
                                        </FormLabel>
                                        <div className="text-xs text-muted-foreground">
                                            Used only when “Consent gate” is enabled (DTMF 1 accept / 2 deny).
                                        </div>
                                        {!modalConsentEnabled && (
                                            <div className="text-xs text-muted-foreground">
                                                Enable “Consent gate” in <span className="font-medium text-foreground">Settings</span> to select a consent prompt recording.
                                            </div>
                                        )}
                                        <div className="text-xs text-muted-foreground">
                                            Current:{' '}
                                            <span className="font-mono">
                                                {modalConsentEnabled
                                                    ? String((campaignModalMode === 'create' ? (createForm as any).consent_media_uri : (editForm as any).consent_media_uri) || '(not set)')
                                                    : '(disabled)'}
                                            </span>
                                            {pendingConsentFile && (
                                                <>
                                                    {' '}
                                                    · Queued: <span className="font-mono">{pendingConsentFile.name}</span>
                                                </>
                                            )}
                                        </div>
                                        <div className="flex items-center gap-2 flex-wrap">
                                            {(() => {
                                                const currentUri = String(
                                                    (campaignModalMode === 'create' ? (createForm as any).consent_media_uri : (editForm as any).consent_media_uri) || ''
                                                ).trim();
                                                const hasCurrent = Boolean(currentUri);
                                                const inLibrary = hasCurrent && recordingsLibrary.some(r => r.media_uri === currentUri);
                                                return (
                                                    <Select
                                                        className="min-w-[320px] disabled:opacity-50"
                                                        disabled={!modalConsentEnabled}
                                                        value={currentUri}
                                                        onChange={e => setRecordingUri('consent', e.target.value)}
                                                    >
                                                        <option value="">Select a recording…</option>
                                                        {hasCurrent && !inLibrary && (
                                                            <option value={currentUri}>{currentUri}</option>
                                                        )}
                                                        {recordingsLibrary.map(r => (
                                                            <option key={r.media_uri} value={r.media_uri}>
                                                                {r.filename}
                                                            </option>
                                                        ))}
                                                    </Select>
                                                );
                                            })()}
                                        </div>
                                        <div className="flex items-center gap-2 flex-wrap">
                                            <TextInput
                                                type="file"
                                                accept=".wav,.ulaw,audio/wav"
                                                onChange={e => {
                                                    setPendingConsentFile(e.target.files?.[0] || null);
                                                }}
                                            />
                                            <button
                                                className="inline-flex items-center gap-2 px-3 py-2 rounded-lg border hover:bg-muted text-sm disabled:opacity-50"
                                                disabled={!modalConsentEnabled || !pendingConsentFile}
                                                onClick={async () => {
                                                    if (!pendingConsentFile) return;
                                                    try {
                                                        const uri = await uploadRecordingToLibrary('consent', pendingConsentFile);
                                                        await setRecordingUri('consent', uri);
                                                        setPendingConsentFile(null);
                                                    } catch (e: any) {
                                                        setNotice({
                                                            type: 'error',
                                                            message: e?.response?.data?.detail || e?.message || 'Failed to upload consent recording'
                                                        });
                                                    }
                                                }}
                                            >
                                                <Upload className="w-4 h-4" /> Upload
                                            </button>
                                            <button
                                                className={`inline-flex items-center gap-2 px-3 py-2 rounded-lg border text-sm disabled:opacity-50 ${audioPreview?.playing &&
                                                    audioPreview?.mediaUri ===
                                                    String(
                                                        (campaignModalMode === 'create'
                                                            ? (createForm as any).consent_media_uri
                                                            : (editForm as any).consent_media_uri) || ''
                                                    ).trim()
                                                    ? 'bg-emerald-600 text-white border-emerald-700 hover:bg-emerald-600'
                                                    : 'hover:bg-muted'
                                                    }`}
                                                disabled={!modalConsentEnabled || !String((campaignModalMode === 'create' ? (createForm as any).consent_media_uri : (editForm as any).consent_media_uri) || '').trim()}
                                                onClick={() => {
                                                    const uri = String((campaignModalMode === 'create' ? (createForm as any).consent_media_uri : (editForm as any).consent_media_uri) || '').trim();
                                                    if (uri) previewRecordingByUri(uri);
                                                }}
                                            >
                                                {(() => {
                                                    const uri = String((campaignModalMode === 'create' ? (createForm as any).consent_media_uri : (editForm as any).consent_media_uri) || '').trim();
                                                    const playing = Boolean(audioPreview?.playing && audioPreview?.mediaUri === uri);
                                                    if (!playing) return <>Preview</>;
                                                    const ct = audioPreview?.currentTime || 0;
                                                    const dur = audioPreview?.duration || 0;
                                                    const pct = dur > 0 ? Math.min(100, Math.round((ct / dur) * 100)) : 0;
                                                    return (
                                                        <>
                                                            <Play className="w-4 h-4" /> {formatSeconds(ct)} / {dur ? formatSeconds(dur) : '--:--'} ({pct}%)
                                                        </>
                                                    );
                                                })()}
                                            </button>
                                        </div>
                                    </div>

                                    <div className="border rounded-lg p-3 space-y-3">
                                        <FormLabel
                                            tooltip="Recording left when AMD indicates MACHINE/NOTSURE and voicemail drop is enabled."
                                            className="mb-0"
                                        >
                                            Voicemail drop
                                        </FormLabel>
                                        <div className="text-xs text-muted-foreground">
                                            Used only when “Voicemail drop” is enabled and AMD indicates MACHINE/NOTSURE.
                                        </div>
                                        {!modalVoicemailEnabled && (
                                            <div className="text-xs text-muted-foreground">
                                                Enable “Voicemail drop” in <span className="font-medium text-foreground">Settings</span> to select a voicemail recording.
                                            </div>
                                        )}
                                        <div className="text-xs text-muted-foreground">
                                            Current:{' '}
                                            <span className="font-mono">
                                                {modalVoicemailEnabled
                                                    ? String((campaignModalMode === 'create' ? (createForm as any).voicemail_drop_media_uri : (editForm as any).voicemail_drop_media_uri) || '(not set)')
                                                    : '(disabled)'}
                                            </span>
                                            {pendingVoicemailFile && (
                                                <>
                                                    {' '}
                                                    · Queued: <span className="font-mono">{pendingVoicemailFile.name}</span>
                                                </>
                                            )}
                                        </div>
                                        <div className="flex items-center gap-2 flex-wrap">
                                            {(() => {
                                                const currentUri = String(
                                                    (campaignModalMode === 'create'
                                                        ? (createForm as any).voicemail_drop_media_uri
                                                        : (editForm as any).voicemail_drop_media_uri) || ''
                                                ).trim();
                                                const hasCurrent = Boolean(currentUri);
                                                const inLibrary = hasCurrent && recordingsLibrary.some(r => r.media_uri === currentUri);
                                                return (
                                                    <Select
                                                        className="min-w-[320px] disabled:opacity-50"
                                                        disabled={!modalVoicemailEnabled}
                                                        value={currentUri}
                                                        onChange={e => setRecordingUri('voicemail', e.target.value)}
                                                    >
                                                        <option value="">Select a recording…</option>
                                                        {hasCurrent && !inLibrary && (
                                                            <option value={currentUri}>{currentUri}</option>
                                                        )}
                                                        {recordingsLibrary.map(r => (
                                                            <option key={r.media_uri} value={r.media_uri}>
                                                                {r.filename}
                                                            </option>
                                                        ))}
                                                    </Select>
                                                );
                                            })()}
                                        </div>
                                        <div className="flex items-center gap-2 flex-wrap">
                                            <TextInput
                                                type="file"
                                                accept=".wav,.ulaw,audio/wav"
                                                onChange={e => {
                                                    setPendingVoicemailFile(e.target.files?.[0] || null);
                                                }}
                                            />
                                            <button
                                                className="inline-flex items-center gap-2 px-3 py-2 rounded-lg border hover:bg-muted text-sm disabled:opacity-50"
                                                disabled={!modalVoicemailEnabled || !pendingVoicemailFile}
                                                onClick={async () => {
                                                    if (!pendingVoicemailFile) return;
                                                    try {
                                                        const uri = await uploadRecordingToLibrary('voicemail', pendingVoicemailFile);
                                                        await setRecordingUri('voicemail', uri);
                                                        setPendingVoicemailFile(null);
                                                    } catch (e: any) {
                                                        setNotice({
                                                            type: 'error',
                                                            message: e?.response?.data?.detail || e?.message || 'Failed to upload voicemail recording'
                                                        });
                                                    }
                                                }}
                                            >
                                                <Upload className="w-4 h-4" /> Upload
                                            </button>
                                            <button
                                                className={`inline-flex items-center gap-2 px-3 py-2 rounded-lg border text-sm disabled:opacity-50 ${audioPreview?.playing &&
                                                    audioPreview?.mediaUri ===
                                                    String(
                                                        (campaignModalMode === 'create'
                                                            ? (createForm as any).voicemail_drop_media_uri
                                                            : (editForm as any).voicemail_drop_media_uri) || ''
                                                    ).trim()
                                                    ? 'bg-emerald-600 text-white border-emerald-700 hover:bg-emerald-600'
                                                    : 'hover:bg-muted'
                                                    }`}
                                                disabled={!modalVoicemailEnabled || !String((campaignModalMode === 'create' ? (createForm as any).voicemail_drop_media_uri : (editForm as any).voicemail_drop_media_uri) || '').trim()}
                                                onClick={() => {
                                                    const uri = String((campaignModalMode === 'create' ? (createForm as any).voicemail_drop_media_uri : (editForm as any).voicemail_drop_media_uri) || '').trim();
                                                    if (uri) previewRecordingByUri(uri);
                                                }}
                                            >
                                                {(() => {
                                                    const uri = String((campaignModalMode === 'create' ? (createForm as any).voicemail_drop_media_uri : (editForm as any).voicemail_drop_media_uri) || '').trim();
                                                    const playing = Boolean(audioPreview?.playing && audioPreview?.mediaUri === uri);
                                                    if (!playing) return <>Preview</>;
                                                    const ct = audioPreview?.currentTime || 0;
                                                    const dur = audioPreview?.duration || 0;
                                                    const pct = dur > 0 ? Math.min(100, Math.round((ct / dur) * 100)) : 0;
                                                    return (
                                                        <>
                                                            <Play className="w-4 h-4" /> {formatSeconds(ct)} / {dur ? formatSeconds(dur) : '--:--'} ({pct}%)
                                                        </>
                                                    );
                                                })()}
                                            </button>
                                        </div>
                                    </div>

                                    {campaignModalMode === 'create' && (
                                        <div className="text-xs text-muted-foreground">
                                            If you queue new files and don’t click Upload, they will upload to the shared recording library during campaign creation.
                                        </div>
                                    )}
                                </div>
                            ) : campaignModalStep === 'setup' ? (
                                <div className="space-y-3">
                                    <div className="text-sm text-muted-foreground">
                                        Add this to <span className="font-mono">/etc/asterisk/extensions_custom.conf</span> and reload the dialplan.
                                    </div>
                                    <div className="rounded-lg border bg-muted/20 p-3 text-sm">
                                        <div className="font-medium">Generated from current campaign settings</div>
                                        <div className="text-xs text-muted-foreground mt-1">
                                            Consent enabled: <span className="font-mono">{String(modalConsentEnabled)}</span>
                                            {' · '}
                                            Voicemail drop enabled: <span className="font-mono">{String(modalVoicemailEnabled)}</span>
                                        </div>
                                        <div className="text-xs text-muted-foreground mt-1">
                                            Replace <span className="font-mono">asterisk-ai-voice-agent</span> with your configured ARI app name if different.
                                        </div>
                                    </div>
                                    <div className="rounded-lg border bg-muted/10 p-3 text-xs text-muted-foreground">
                                        <div className="font-medium text-foreground">Legend</div>
                                        <div className="mt-1">
                                            <span className="text-red-700 font-medium">Red</span> lines are commented out (prefixed with <span className="font-mono">;</span>) to match the current campaign settings.
                                        </div>
                                        <div className="mt-1">
                                            If you later enable the feature again, re-copy this snippet so those lines are uncommented.
                                        </div>
                                    </div>
                                    <pre className="bg-muted/30 rounded-lg p-3 overflow-x-auto text-xs">
                                        {modalDialplanSnippetForDisplayAndCopy.split('\n').map((line, idx) => {
                                            const group = classifyDialplanLine(line);
                                            const isInactive =
                                                (group === 'consent' && !modalConsentEnabled) ||
                                                (group === 'voicemail' && !modalVoicemailEnabled);
                                            const cls = isInactive && _isCommented(line) ? 'text-red-700' : 'text-foreground';
                                            return (
                                                <span key={idx} className={cls}>
                                                    {line}
                                                    {'\n'}
                                                </span>
                                            );
                                        })}
                                    </pre>
                                    <div className="flex items-center gap-2">
                                        <button
                                            className="inline-flex items-center gap-2 px-3 py-2 rounded-lg border hover:bg-muted text-sm"
                                            onClick={async () => {
                                                const ok = await copyTextToClipboard(modalDialplanSnippetForDisplayAndCopy);
                                                if (ok) setNotice({ type: 'success', message: 'Dialplan copied to clipboard' });
                                                else setNotice({ type: 'error', message: 'Clipboard copy failed (try selecting the text manually)' });
                                            }}
                                        >
                                            <Copy className="w-4 h-4" /> Copy
                                        </button>
                                    </div>
                                    {(modalConsentEnabled || modalVoicemailEnabled) && (
                                        <div className="text-xs text-muted-foreground">
                                            If you change consent/voicemail settings later, re-check this tab and update the dialplan if needed.
                                        </div>
                                    )}
                                </div>
                            ) : (
                                <div className="space-y-4">
                                    <div className="border rounded-lg p-3">
                                        <div className="font-medium text-sm">Advanced AMD settings</div>
                                        <div className="text-xs text-muted-foreground mt-1">
                                            AMD() positional args. Leave blank to use defaults.
                                        </div>
                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mt-3">
                                            {([
                                                ['initial_silence_ms', 'Initial silence (ms)'],
                                                ['greeting_ms', 'Greeting (ms)'],
                                                ['after_greeting_silence_ms', 'After greeting silence (ms)'],
                                                ['total_analysis_time_ms', 'Total analysis time (ms)'],
                                                ['minimum_word_length_ms', 'Min word length (ms)'],
                                                ['between_words_silence_ms', 'Between words silence (ms)'],
                                                ['maximum_number_of_words', 'Max number of words'],
                                                ['silence_threshold', 'Silence threshold'],
                                                ['maximum_word_length_ms', 'Max word length (ms)']
                                            ] as Array<[string, string]>).map(([key, label]) => {
                                                const form = campaignModalMode === 'create' ? createForm : editForm;
                                                const value = (form.amd_options || {})[key] ?? '';
                                                return (
                                                    <div key={key}>
                                                        <Field label={label} help={amdTooltipForKey(key)}>
                                                            <TextInput
                                                                value={value}
                                                                onChange={e => {
                                                                    const v = e.target.value;
                                                                    const next = { ...(form.amd_options || {}) };
                                                                    if (v === '' || v == null) delete next[key];
                                                                    else next[key] = Number(v);
                                                                    campaignModalMode === 'create'
                                                                        ? setCreateForm(p => ({ ...p, amd_options: next }))
                                                                        : setEditForm(p => ({ ...p, amd_options: next }));
                                                                }}
                                                                className="mt-1"
                                                                placeholder="(blank)"
                                                            />
                                                        </Field>
                                                    </div>
                                                );
                                            })}
                                        </div>
                                    </div>
                                </div>
                            )}

                        </div>
                    </Modal>
                )
            }

            {/* Recycle modal */}
            {
                recycleLeadRow && (
                    <Modal isOpen={true} title="Retry lead" onClose={() => setRecycleLeadRow(null)}>
                        <div className="space-y-3">
                            <div className="text-sm">
                                Lead: <span className="font-mono">{recycleLeadRow.phone_number}</span>
                            </div>
                            <label className="flex items-start gap-2 text-sm">
                                <TextInput type="radio" checked={recycleMode === 'redial'} onChange={() => setRecycleMode('redial')} />
                                <span>
                                    <span className="font-medium">Re-dial</span><HelpTooltip content="Keep attempt history and return this lead to pending." ariaLabel="Re-dial help" />
                                    <div className="text-xs text-muted-foreground">Keep attempt history; set lead back to pending.</div>
                                </span>
                            </label>
                            <label className="flex items-start gap-2 text-sm">
                                <TextInput type="radio" checked={recycleMode === 'reset'} onChange={() => setRecycleMode('reset')} />
                                <span>
                                    <span className="font-medium">Reset completely</span><HelpTooltip content="Delete this lead’s attempts, reset counters, and return it to pending." ariaLabel="Reset completely help" />
                                    <div className="text-xs text-muted-foreground">Delete attempts for this lead and reset counters; then re-queue.</div>
                                </span>
                            </label>
                            <div className="flex justify-end gap-2">
                                <button className="px-3 py-2 rounded-lg border hover:bg-muted text-sm" onClick={() => setRecycleLeadRow(null)}>
                                    Cancel
                                </button>
                                <button
                                    className="px-3 py-2 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 text-sm"
                                    onClick={async () => {
                                        const leadId = recycleLeadRow.id;
                                        setRecycleLeadRow(null);
                                        await recycleLead(leadId, recycleMode);
                                    }}
                                >
                                    Confirm
                                </button>
                            </div>
                        </div>
                    </Modal>
                )
            }

            {/* Call history inline modal */}
            {
                callHistoryModalId && (
                    <Modal
                        isOpen={true}
                        title="Call History"
                        onClose={() => {
                            setCallHistoryModalId(null);
                            setCallHistoryRecord(null);
                            setCallHistoryError(null);
                        }}
                    >
                        {callHistoryLoading ? (
                            <div className="flex items-center gap-2 text-muted-foreground text-sm">
                                <RefreshCw className="w-4 h-4 animate-spin" /> Loading…
                            </div>
                        ) : callHistoryError ? (
                            <div className="text-sm text-red-600">{callHistoryError}</div>
                        ) : callHistoryRecord ? (
                            <div className="space-y-3">
                                <div className="text-sm">
                                    <div className="text-xs text-muted-foreground">Call ID</div>
                                    <div className="font-mono">{callHistoryRecord.call_id}</div>
                                </div>
                                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">
                                    <div>
                                        <div className="text-xs text-muted-foreground">Number</div>
                                        <div className="font-mono">{callHistoryRecord.caller_number || '-'}</div>
                                    </div>
                                    <div>
                                        <div className="text-xs text-muted-foreground">Name</div>
                                        <div>{callHistoryRecord.caller_name || '-'}</div>
                                    </div>
                                    <div>
                                        <div className="text-xs text-muted-foreground">Outcome</div>
                                        <div className="font-medium">{callHistoryRecord.outcome || '-'}</div>
                                    </div>
                                    <div>
                                        <div className="text-xs text-muted-foreground">Duration</div>
                                        <div className="font-medium">{Math.round(callHistoryRecord.duration_seconds || 0)}s</div>
                                    </div>
                                </div>
                                {callHistoryRecord.error_message && (
                                    <div className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-700">{callHistoryRecord.error_message}</div>
                                )}
                                <div>
                                    <div className="font-medium text-sm mb-1">Transcript</div>
                                    <div className="bg-muted/30 rounded-lg p-3 max-h-64 overflow-y-auto text-sm space-y-2">
                                        {(callHistoryRecord.conversation_history || []).length ? (
                                            callHistoryRecord.conversation_history.map((m: any, idx: number) => (
                                                <div key={idx}>
                                                    <div className="text-xs text-muted-foreground">{m.role}</div>
                                                    <div>{m.content}</div>
                                                </div>
                                            ))
                                        ) : (
                                            <div className="text-muted-foreground">No transcript available.</div>
                                        )}
                                    </div>
                                </div>
                                {(() => {
                                    const preCall = (callHistoryRecord.pre_call_tool_calls || []) as PhaseToolCall[];
                                    const inCall = (callHistoryRecord.tool_calls || []) as InCallToolCall[];
                                    const postCall = (callHistoryRecord.post_call_tool_calls || []) as PhaseToolCall[];
                                    const total = preCall.length + inCall.length + postCall.length;
                                    if (total === 0) return null;
                                    return (
                                        <div>
                                            <div className="font-medium text-sm mb-2">Tool Executions ({total})</div>
                                            <div className="space-y-4">
                                                {preCall.length > 0 && <PhaseToolGroup phase="pre_call" entries={preCall} />}
                                                {inCall.length > 0 && <InCallToolGroup entries={inCall} />}
                                                {postCall.length > 0 && <PhaseToolGroup phase="post_call" entries={postCall} />}
                                            </div>
                                        </div>
                                    );
                                })()}
                            </div>
                        ) : (
                            <div className="text-sm text-muted-foreground">No record loaded.</div>
                        )}
                    </Modal>
                )
            }
        </div >
    );
};

export default CallSchedulingPage;
