import { showServiceRecovery, serviceRefusalMessage } from '../../utils/serviceRecovery';
import {ariFields, ariAliases, ariStorageKey, providerKeyFields} from '../../components/config/connectionFields';
import axios from 'axios';
import { toast } from 'sonner';
import { useState, useEffect, useCallback, useLayoutEffect, useMemo, useRef } from 'react';
import { useAsyncScope } from '../../hooks/useAsyncScope';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import {PageHeader} from '../../components/ui/PageHeader';
import {SaveBar} from '../../components/ui/SaveBar';
import {Button} from '../../components/ui/Button';
import HelpTooltip from '../../components/ui/HelpTooltip';
import {StatusBadge} from '../../components/ui/StatusBadge';
import {useSettingsForm, type SaveResult} from '../../hooks/useSettingsForm';
import {settingsSaveResult, type SettingsResponse} from '../../hooks/settingsSaveResult';
import { AlertTriangle, AlertCircle, CheckCircle, XCircle, Loader2, KeyRound } from 'lucide-react';
import { ConfigSection } from '../../components/ui/ConfigSection';
import { ConfigCard } from '../../components/ui/ConfigCard';
import { TextArea } from '../../components/ui/TextArea';
import { TextInput } from '../../components/ui/TextInput';
import { Toggle } from '../../components/ui/Toggle';
import { FormInput, FormLabel, FormSelect, FormSwitch } from '../../components/ui/FormComponents';
import { ProviderCredentialGuide, ProviderSecretInput } from '../../components/config/providers/ProviderCredentialGuide';
import { envString, envStrings, hasEnvValue, isSecretMarker, type EnvValue } from '../../utils/envValue';
import { Link } from 'react-router-dom';
import {
    getOutboundPbxTypeOptions,
    normalizeOutboundPbxType,
} from '../../utils/outboundPbx';

import { CallExportCard } from './CallExportCard';
import { SectionChips } from '../../components/shell/SectionChips';

// B4 saved-vs-running summary. Values are never returned by the API.
interface PendingEnv {
    pending: boolean; count: number;
    variables: { name: string; containers: string[]; change: 'changed' | 'added' | 'removed'; secret: boolean }[];
    containers_to_restart: string[]; unknown_containers: string[];
}
const CONTAINER_NAMES: Record<string, string> = { ai_engine: 'AI Engine', local_ai_server: 'Local AI Server', admin_ui: 'Admin UI' };
const ENV_CHIPS: Record<'ai-engine' | 'local-ai' | 'system', { id: string; label: string }[]> = {
    'ai-engine': [
        { id: 'env-asterisk', label: 'Asterisk' }, { id: 'env-keys', label: 'Keys' }, { id: 'env-credentials', label: 'Credentials' },
        { id: 'env-email', label: 'Email' }, { id: 'env-health', label: 'Health' }, { id: 'env-network', label: 'Network' },
        { id: 'env-local-ai', label: 'Local AI' }, { id: 'env-logging', label: 'Logging' }, { id: 'env-diagnostics', label: 'Diagnostics' },
    ],
    'local-ai': [
        { id: 'env-server-bind', label: 'Server bind' }, { id: 'env-runtime', label: 'Runtime & logging' }, { id: 'env-stt', label: 'STT' },
        { id: 'env-tts', label: 'TTS' }, { id: 'env-llm', label: 'LLM' }, { id: 'env-advanced-llm', label: 'Advanced LLM' },
    ],
    system: [
        { id: 'env-time-zone', label: 'Time zone' }, { id: 'env-auth', label: 'Authentication' }, { id: 'env-admin-server', label: 'Admin UI server' },
        { id: 'env-health-urls', label: 'Health URLs' }, { id: 'env-call-history', label: 'Call history' }, { id: 'env-database-export', label: 'Database export' },
        { id: 'env-backfill', label: 'Backfill' }, { id: 'env-outbound', label: 'Outbound campaign' }, { id: 'env-permissions', label: 'Container permissions' },
        { id: 'env-docker-build', label: 'Docker build' }, { id: 'env-other', label: 'Other variables' },
    ],
};
import { useAuth } from '../../auth/AuthContext';
import { KOKORO_LANGUAGE_OPTIONS, kokoroLanguageForVoice, kokoroVoiceOptions } from '../../config/kokoroVoices';

const PROVIDER_CREDENTIAL_TYPES: Record<string, string[]> = {
    openai_realtime: ['api-key'],
    deepgram: ['api-key'],
    google_live: ['api-key', 'vertex-json'],
    elevenlabs_agent: ['api-key', 'agent-id'],
    grok: ['api-key'],
};
// Additional server-classified credential aliases use the same control in Other Variables.
const managedSecretKeys = new Set([
    'ASTERISK_ARI_PASSWORD', 'HEALTH_API_TOKEN', 'OPENAI_API_KEY', 'GROQ_API_KEY', 'DEEPGRAM_API_KEY',
    'GOOGLE_API_KEY', 'TELNYX_API_KEY', 'RESEND_API_KEY', 'ELEVENLABS_API_KEY', 'XAI_API_KEY',
    'GOOGLE_APPLICATION_CREDENTIALS', 'SMTP_PASSWORD', 'LOCAL_WS_AUTH_TOKEN', 'KROKO_API_KEY',
    'KOKORO_API_KEY', 'LOCAL_LLM_API_KEY', 'JWT_SECRET', 'VICIDIAL_API_PASS', 'AAVA_EXPORT_DB_URL',
]);
const MODULAR_PROVIDER_KEY_RE = /_(stt|llm|tts|vad)$/;

interface PerInstanceCredentialRow {
    providerKey: string;
    kind: string;
    credentialType: string;
    state: 'file_uploaded' | 'configured_file' | 'legacy_shared_file' | 'env_var_ref' | 'not_configured' | 'inline_value';
    path?: string;
    envVar?: string;
    inlineValue?: string;
    uploadedAt?: number;
}

type ApplyStep = { service: string; method: string; endpoint: string };

const localPrompting = {LOCAL_LLM_CHAT_FORMAT:'Chat Format', LOCAL_LLM_VOICE_PREAMBLE:'Voice Preamble'};

type EnvTab = 'ai-engine' | 'local-ai' | 'system';

type Draft = {values: Record<string,string>; secrets: Record<string,string>};
const blankDraft = (): Draft => ({values:{}, secrets:{}});
// Read-only value owned by another page: greyed input with a "Managed on X" link beneath.
function ManagedField({ label, value, to, place }: { label: string; value: string; to: string; place: string }) {
    return <div className="space-y-1">
        {/* The input comes first in the DOM so the label names it, not the help button. */}
        <label className="flex flex-col gap-1 text-sm font-medium">
            <TextInput readOnly value={value} className="order-last cursor-not-allowed bg-surface-2 text-muted-foreground"/>
            <span className="flex items-center gap-1">{label}<HelpTooltip content={`Read-only here. Change it on the ${place} page.`} ariaLabel={`${label} help`} /></span>
        </label>
        <Link to={to} aria-label={`${label} — Managed on ${place}`} className="text-xs text-muted-foreground hover:underline">{`Managed on ${place}`}</Link>
    </div>;
}

const EnvPage = () => {
    const {token, loading} = useAuth();
    return <EnvironmentEditor key={JSON.stringify([token, loading])}/>;
};
const EnvironmentEditor = () => {
    const { confirm } = useConfirmDialog();
    const { token, loading: authLoading } = useAuth();
    const { isMounted, beginRead, cancelRead } = useAsyncScope();
    const authScope = useMemo(() => ({ token, authLoading }), [token, authLoading]);
    const currentAuth = useRef(authScope);
    const operation = useRef<object | null>(null);
    const [operationBusy, setOperationBusy] = useState(false);
    const [statusKnown, setStatusKnown] = useState(false);
    const [savedEnv, setSavedEnv] = useState<Record<string, EnvValue>>({});
    const form = useSettingsForm<Draft>({
        initial: blankDraft, load: async () => blankDraft(), acceptedValue: blankDraft,
        beforeSave: () => approveSave(), save: submitted => saveEnvironment(submitted), invalidate: ['home','providers','changes'],
    });
    const changes = form.value?.values ?? {};
    const secretChanges = form.value?.secrets ?? {};
    const env = useMemo(() => ({ ...envStrings(savedEnv), ...changes }), [savedEnv, changes]);
    const [loading, setLoading] = useState(true);
    const configuredSenseVoiceLanguage = (env['SHERPA_SENSE_VOICE_LANGUAGE'] || 'auto').trim().toLowerCase();
    const displayedSenseVoiceLanguage = ['auto', 'zh', 'en', 'ja', 'ko', 'yue'].includes(configuredSenseVoiceLanguage) ? configuredSenseVoiceLanguage : 'auto';
    const [ariTestResult, setAriTestResult] = useState<{success: boolean; message?: string; error?: string; asterisk_version?: string} | null>(null);
    const [ariTesting, setAriTesting] = useState(false);
    const [pendingRestart, setPendingRestart] = useState(false);
    const [restartingEngine, setRestartingEngine] = useState(false);
    const [applyPlan, setApplyPlan] = useState<ApplyStep[]>([]);
    const [pendingEnv, setPendingEnv] = useState<PendingEnv | null>(null);
    const [showDifferences, setShowDifferences] = useState(false);
    const [changedKeys, setChangedKeys] = useState<string[]>([]);
    const [showAdvancedKokoro, setShowAdvancedKokoro] = useState(false);
    const [showAdvancedSttSegment, setShowAdvancedSttSegment] = useState(false);
    const [localCaps, setLocalCaps] = useState<Record<string, any> | null>(null);
    const [smtpTestTo, setSmtpTestTo] = useState('');
    const [smtpTesting, setSmtpTesting] = useState(false);
    const [smtpTestResult, setSmtpTestResult] = useState<{success: boolean; message?: string; error?: string} | null>(null);
    const [providerFields,setProviderFields] = useState(providerKeyFields);
    const [perInstanceRows, setPerInstanceRows] = useState<PerInstanceCredentialRow[]>([]);
    const [perInstanceLoading, setPerInstanceLoading] = useState(false);
    const [savedCallHistoryRedactionMode, setSavedCallHistoryRedactionMode] = useState('strict');

    const [error, setError] = useState<string | null>(null);

    useLayoutEffect(() => {
        currentAuth.current = authScope;
        setLoading(true);
        setSavedEnv({});
        form.reset();
        setPerInstanceRows([]);
        setProviderFields(providerKeyFields());
        setApplyPlan([]);
        setPendingRestart(false);
        setStatusKnown(false);
        setOperationBusy(false);
        setRestartingEngine(false);
        setAriTesting(false);
        setSmtpTesting(false);
        setAriTestResult(null);
        setSmtpTestResult(null);
        return () => {
            operation.current = null;
            for (const key of ['env', 'env-status', 'credentials', 'capabilities']) cancelRead(key);
        };
    }, [authScope, cancelRead]);

    const startOperation = () => {
        if (!isMounted() || authLoading || !token || loading || operation.current) return null;
        const owner = {};
        operation.current = owner;
        setOperationBusy(true);
        return {
            isCurrent: () => isMounted() && currentAuth.current === authScope && operation.current === owner,
            finish: () => {
                if (operation.current !== owner) return;
                operation.current = null;
                if (isMounted()) setOperationBusy(false);
            },
        };
    };

    // Tab state with URL hash support
    const getInitialTab = (): EnvTab => {
        const hash = window.location.hash.replace('#', '');
        if (hash === 'local-ai' || hash === 'system') return hash;
        return 'ai-engine';
    };
    const [activeTab, setActiveTab] = useState<EnvTab>(getInitialTab);

    // Update URL hash when tab changes
    const handleTabChange = (tab: EnvTab) => {
        setActiveTab(tab);
        window.history.replaceState(null, '', `#${tab}`);
    };

    // Listen for hash changes (back/forward navigation)
    useEffect(() => {
        const handleHashChange = () => {
            const hash = window.location.hash.replace('#', '');
            if (hash === 'ai-engine' || hash === 'local-ai' || hash === 'system') {
                setActiveTab(hash);
            }
        };
        window.addEventListener('hashchange', handleHashChange);
        return () => window.removeEventListener('hashchange', handleHashChange);
    }, []);

    useEffect(() => {
        if (activeTab !== 'system' || loading) return;
        const section = new URLSearchParams(window.location.search).get('section');
        if (section !== 'call-history') return;
        const frame = window.requestAnimationFrame(() => {
            document.getElementById('call-history-privacy')?.scrollIntoView({ block: 'start' });
        });
        return () => window.cancelAnimationFrame(frame);
    }, [activeTab, loading]);

    // Load local AI server capabilities when on local-ai tab
    useEffect(() => {
        if (activeTab !== 'local-ai' || authLoading || !token) return;
        const request = beginRead('capabilities');
        if (!request) return;
        const loadCaps = async () => {
            try {
                const res = await axios.get('/api/local-ai/capabilities', {
                    headers: { Authorization: `Bearer ${token}` }, signal: request.signal, timeout: 15000
                });
                if (request.isCurrent()) setLocalCaps(res.data || null);
            } catch {
                // Best-effort; capabilities unavailable if local_ai_server is not running.
            } finally { request.finish(); }
        };
        void loadCaps();
        return () => cancelRead('capabilities');
    }, [activeTab, authLoading, token, beginRead, cancelRead]);

    const kokoroMode = (env['KOKORO_MODE'] || 'local').toLowerCase();
    const llmRemote = (env['LOCAL_LLM_BACKEND'] || '').trim().toLowerCase() === 'openai_compatible';
    const showHfKokoroMode = showAdvancedKokoro || kokoroMode === 'hf';
    const sttBackend = env['LOCAL_STT_BACKEND'] || 'vosk';
    const whisperFamilyStt = sttBackend === 'faster_whisper' || sttBackend === 'whisper_cpp';
    const gpuAvailable = (() => {
        const raw = (env['GPU_AVAILABLE'] || '').trim().toLowerCase();
        return ['1', 'true', 'yes', 'on'].includes(raw);
    })();

    /**
     * Enumerate all full-agent provider instances and probe each for credential status.
     * Read-only audit — actual uploads happen on the Providers page.
     */
    const fetchPerInstanceCredentials = useCallback(async () => {
        const request = beginRead('credentials');
        if (!request) return;
        const options = { signal: request.signal, timeout: 15000, headers: { Authorization: `Bearer ${token}` } };
        const current = () => request.isCurrent() && currentAuth.current === authScope;
        setPerInstanceLoading(true);
        try {
            const yamlRes = await axios.get('/api/config/yaml', options);
            if (!current()) return;
            // The /yaml endpoint returns {content: "<yaml string>"} or the parsed object.
            let providers: Record<string, any> = {};
            const raw = yamlRes.data?.content || yamlRes.data;
            if (typeof raw === 'string') {
                // Avoid pulling in js-yaml just for this — let the backend's /api/config
                // endpoint give us a structured view if /yaml returned a string.
                const cfgRes = await axios.get('/api/config', options);
                if (!current()) return;
                providers = cfgRes.data?.providers || {};
            } else {
                providers = raw?.providers || {};
            }

            setProviderFields(providerKeyFields(providers));

            // For each provider entry, probe the credentials endpoint. The backend
            // returns the authoritative provider kind (it knows about legacy
            // `type: full` entries, custom keys like `acme_voice`, and applies
            // the same full-agent inference the engine uses) plus the list of
            // credentials valid for that kind. Use that response — don't gate
            // on a frontend whitelist of canonical keys, which would silently
            // omit custom-keyed full-agent providers.
            const entries = (Object.entries(providers) as Array<[string, any]>)
                .filter(([key]) => !MODULAR_PROVIDER_KEY_RE.test(key));
            const tasks = entries.map(async ([key, cfg]) => {
                let credStatus: any = {};
                let kind: string | null = null;
                try {
                    const res = await axios.get(`/api/config/providers/${encodeURIComponent(key)}/credentials`, options);
                    if (!current()) return [];
                    credStatus = res.data?.credentials || {};
                    kind = (res.data?.type || null) as string | null;
                } catch {
                    // 400/404 here means the backend doesn't recognise this entry as a
                    // full-agent provider (modular providers, unknown kinds, in-flight
                    // creations). Skip it — modular providers don't have per-instance
                    // credential files in this design.
                    return [];
                }

                if (!kind) return [];

                // If the backend reports a kind we don't know about locally, fall back
                // to api-key as the only credential to render (covers future provider
                // kinds added server-side without a frontend update).
                const credTypes = PROVIDER_CREDENTIAL_TYPES[kind] ?? ['api-key'];
                const rows: PerInstanceCredentialRow[] = [];

                for (const credentialType of credTypes) {
                    const status = credStatus[credentialType] || {};
                    // Match the YAML field associated with this credential.
                    const inlineField =
                        credentialType === 'api-key' ? 'api_key' :
                        credentialType === 'agent-id' ? 'agent_id' :
                        credentialType === 'vertex-json' ? 'credentials_path' : null;
                    const inlineValue = inlineField ? (cfg?.[inlineField] || '') : '';
                    const isEnvRef = typeof inlineValue === 'string' && inlineValue.trim().startsWith('${');

                    let state: PerInstanceCredentialRow['state'];
                    if (!status.configured) state = 'not_configured';
                    else if (status.uploaded) state = 'file_uploaded';
                    else if (status.source === 'legacy_shared_file') state = 'legacy_shared_file';
                    else if (status.source === 'configured_file' || status.source === 'legacy_env_file') state = 'configured_file';
                    else if (status.source === 'env_var' || status.source === 'legacy_env' || isEnvRef) state = 'env_var_ref';
                    else if (status.source === 'inline' || (inlineValue && typeof inlineValue === 'string' && inlineValue.trim())) state = 'inline_value';
                    else state = 'not_configured';

                    rows.push({
                        providerKey: key,
                        kind,
                        credentialType,
                        state,
                        path: status.path,
                        envVar: status.env_var || (isEnvRef
                            ? inlineValue.trim().replace(/^\$\{/, '').replace(/\}$/, '').split(':-')[0]
                            : undefined),
                        inlineValue: !isEnvRef && state === 'inline_value' ? '(inline value)' : undefined,
                        uploadedAt: status.uploaded_at,
                    });
                }
                return rows;
            });

            const all = (await Promise.all(tasks)).flat();
            if (current()) setPerInstanceRows(all);
        } catch {
            // Best-effort; leave the section empty.
            if (current()) setPerInstanceRows([]);
        } finally {
            if (current()) setPerInstanceLoading(false);
            request.finish();
        }
    }, [beginRead, token, authScope]);

    // Only drift status describes the cumulative plan; a save response contains
    // just that write's affected services, and cannot replace this snapshot.
    const refreshApplyStatus = useCallback(async (ownsView: () => boolean) => {
        const request = beginRead('env-status');
        if (!request) return null;
        const current = () => request.isCurrent() && currentAuth.current === authScope && ownsView();
        try {
            const res = await axios.get('/api/config/env/status', {
                headers: { Authorization: `Bearer ${token}` }, signal: request.signal, timeout: 15000,
            });
            if (!current()) return null;
            if (!Array.isArray(res.data?.apply_plan)) throw new Error('Apply status unavailable');
            const plan = res.data.apply_plan as ApplyStep[];
            setApplyPlan(plan);
            setPendingRestart(Boolean(res.data.pending_restart) || plan.length > 0);
            setStatusKnown(true);
            return plan;
        } catch {
            if (!current()) return null;
            setStatusKnown(false);
            return null;
        } finally { request.finish(); }
    }, [beginRead, authScope, token]);

    const fetchPendingEnv = useCallback(async () => {
        if (!token) return;
        try {
            const res = await axios.get<PendingEnv>('/api/config/env/pending', { headers: { Authorization: `Bearer ${token}` }, timeout: 20000 });
            if (isMounted()) setPendingEnv(res.data && Array.isArray(res.data.variables) ? res.data : null);
        } catch {
            if (isMounted()) setPendingEnv(null);
        }
    }, [token, isMounted]);
    useEffect(() => { if (statusKnown) void fetchPendingEnv(); }, [applyPlan, statusKnown, fetchPendingEnv]);

    const fetchEnv = useCallback(async () => {
        if (operation.current || !token || authLoading) return;
        const request = beginRead('env');
        if (!request) return;
        const current = () => request.isCurrent() && currentAuth.current === authScope;
        setLoading(true);
        setError(null);
        setStatusKnown(false);
        try {
            const res = await axios.get('/api/config/env', {
                headers: { Authorization: `Bearer ${token}` }, signal: request.signal, timeout: 15000,
            });
            if (!current()) return;
            const loadedEnv: Record<string, EnvValue> = res.data || {};
            setSavedEnv(Object.fromEntries(Object.entries(loadedEnv).map(([name, value]) =>
                [name, managedSecretKeys.has(name) ? { set: hasEnvValue(value) } : value]
            )));
            form.reset();
            setSavedCallHistoryRedactionMode(
                (envString(loadedEnv.CALL_HISTORY_TOOL_REDACTION_MODE) || 'strict').trim().toLowerCase()
            );
            setShowAdvancedKokoro(envString(loadedEnv.KOKORO_MODE).toLowerCase() === 'hf');
            await refreshApplyStatus(current);
        } catch (err: any) {
            if (!current()) return;
            console.error('Failed to load env');
            setError(err.response?.data?.detail || 'Failed to load environment variables');
        } finally {
            if (current()) setLoading(false);
            request.finish();
        }
    }, [beginRead, token, authLoading, authScope, refreshApplyStatus]);

    const refreshAll = useCallback(() => {
        if (operation.current || authLoading || !token || !isMounted()) return;
        void fetchEnv();
        void fetchPerInstanceCredentials();
    }, [authLoading, token, isMounted, fetchEnv, fetchPerInstanceCredentials]);

    useEffect(() => { refreshAll(); }, [refreshAll]);

    const approvedSave = useRef<ReturnType<typeof startOperation>>(null);
    const approveSave = async (): Promise<boolean> => {
        // Validate ARI Port
        const port = parseInt(env['ASTERISK_ARI_PORT'] || '8088');
        if (isNaN(port) || port < 1 || port > 65535) {
            toast.error('Invalid ARI Port. Must be between 1 and 65535.');
            return false;
        }
        const action = startOperation();
        if (!action) return false;
        const requested = (env.CALL_HISTORY_TOOL_REDACTION_MODE || 'strict').trim().toLowerCase();
        if (requested === 'off' && savedCallHistoryRedactionMode !== 'off') {
            const confirmed = await confirm({
                title: 'Disable Call History redaction?',
                description: 'Future in-call tool diagnostics may store credentials, caller information, free text, and routing data verbatim. These values can also appear in Call History exports and backups.',
                confirmText: 'Disable redaction', variant: 'destructive',
            });
            if (!confirmed || !action.isCurrent()) { action.finish(); return false; }
        }
        approvedSave.current = action;
        return true;
    };
    const saveEnvironment = async ({values, secrets}: Draft): Promise<SaveResult | void> => {
        const action = approvedSave.current;
        approvedSave.current = null;
        if (!action?.isCurrent()) throw new Error('The editor session changed.');
        const requestedRedactionMode = (env.CALL_HISTORY_TOOL_REDACTION_MODE || 'strict').trim().toLowerCase();
        try {
            const envToSave = { ...values, ...secrets };
            if (!isSecretMarker(savedEnv.AAVA_OUTBOUND_PBX_TYPE)) {
                envToSave.AAVA_OUTBOUND_PBX_TYPE = normalizeOutboundPbxType(env.AAVA_OUTBOUND_PBX_TYPE);
            }
            // If file logging is enabled, ensure LOG_FILE_PATH is persisted (UI shows a recommended default).
            const logToFile = (env['LOG_TO_FILE'] || '').toLowerCase();
            const logEnabled = logToFile === '1' || logToFile === 'true' || logToFile === 'on' || logToFile === 'yes';
            if (logEnabled && ('LOG_TO_FILE' in changes || 'LOG_FILE_PATH' in changes) && !isSecretMarker(savedEnv.LOG_FILE_PATH)) {
                envToSave['LOG_FILE_PATH'] = env['LOG_FILE_PATH']?.trim() || '/mnt/asterisk_media/ai-engine.log';
            }

            const response = await axios.post('/api/config/env', envToSave, {
                headers: { Authorization: `Bearer ${token}` }
            });
            if (!action.isCurrent()) return;
            const keys = (response.data?.changed_keys || []) as string[];
            setSavedEnv(previous => ({
                ...previous, ...envToSave,
                ...Object.fromEntries(Object.entries(secrets).map(([key, text]) => [key, { set: Boolean(text) }])),
            }));
            setChangedKeys(keys);
            setSavedCallHistoryRedactionMode(requestedRedactionMode);

            const plan = await refreshApplyStatus(action.isCurrent);
            if (!action.isCurrent()) return;
            if (!plan) toast.warning('Environment saved; apply status is unknown. Refresh before applying changes.');
            return settingsSaveResult(response.data as SettingsResponse);
        } catch (err: any) {
            if (!action.isCurrent()) return;
            // A lost response does not prove the write was rejected.
            setStatusKnown(false);
            console.error('Failed to save env');
            throw new Error(err.response?.status === 401 ? 'Session expired. Please login again.' : 'Failed to save environment variables');
        } finally {
            action.finish();
        }
    };

    const updateEnv = (key: string, value: string) => {
        if (operation.current) return;
        if (isSecretMarker(savedEnv[key])) {
            toast.info('This setting is used as a credential. Replace it under System → Other Variables.');
            return;
        }
        form.setValue(previous => {
            const values = {...previous.values};
            if (value === envString(savedEnv[key])) delete values[key]; else values[key] = value;
            return {...previous, values};
        });
    };

    const handleApplyChanges = async (force: boolean = false) => {
        if (!statusKnown) return;
        const action = startOperation();
        if (!action) return;
        setRestartingEngine(true);
        try {
            if (!applyPlan || applyPlan.length === 0) {
                toast.info('No pending changes to apply');
                return;
            }
            // Apply in safe order: local_ai_server → ai_engine → admin_ui
            const ordered = ['local_ai_server', 'ai_engine', 'admin_ui'];
            const planByService = new Map(applyPlan.map((p) => [p.service, p]));

            // Warn if applying includes admin-ui restart (can invalidate sessions)
            const touchesAdminUI = planByService.has('admin_ui');
            const jwtChanged = changedKeys.includes('JWT_SECRET');
            const restarting = ordered.filter(service => planByService.has(service));
            let calls: number | null = null;
            try {
                const overview = await axios.get('/api/system/docker/overview', { timeout: 30000 });
                calls = overview.data?.calls_in_progress_known ? overview.data.calls_in_progress : null;
            } catch { /* unknown is shown as Unknown */ }
            if (!action.isCurrent()) return;
            const confirmed = await confirm({
                title: touchesAdminUI ? 'Restart Admin UI?' : 'Apply changes?',
                description: [
                    'The listed containers restart with the saved values.',
                    ...(touchesAdminUI ? [jwtChanged ? 'This will restart Admin UI and JWT_SECRET changed. You will be logged out.' : 'This will restart Admin UI and may interrupt your session.'] : []),
                ].join('\n'),
                impact: { containers: restarting, callsInProgress: calls, downtime: 'About a minute per container' },
                confirmText: touchesAdminUI ? 'Continue' : 'Apply changes',
                variant: 'destructive'
            });
            if (!confirmed || !action.isCurrent()) return;

            for (const service of ordered) {
                if (!action.isCurrent()) return;
                const step = planByService.get(service);
                if (!step) continue;

                const endpoint = service === 'ai_engine'
                    ? `${step.endpoint}?force=${force}&recreate=true`
                    : service === 'local_ai_server' ? `${step.endpoint}?recreate=true` : step.endpoint;
                const response = await axios.post(endpoint, {}, {
                    headers: { Authorization: `Bearer ${token}` },
                });
                if (!action.isCurrent()) return;
                if (showServiceRecovery(response.data)) {
                    setStatusKnown(false);
                    return;
                }
                if (response.data.status === 'warning') {
                    setStatusKnown(false);
                    toast.warning(response.data.message || `${service} restart was skipped.`);
                    return;
                }
                if (response.data.status === 'degraded') {
                    setStatusKnown(false);
                    toast.warning(`${service} may not be fully healthy`, { description: response.data.output || 'Check service health, then Refresh before retrying.' });
                    return;
                }
            }

            if (!action.isCurrent()) return;
            if (touchesAdminUI) {
                setStatusKnown(false);
                toast.info('Admin UI restart requested. Refresh after it returns to verify pending changes.');
                return;
            }
            const remaining = await refreshApplyStatus(action.isCurrent);
            if (!action.isCurrent()) return;
            if (remaining === null) toast.warning('Apply request finished; apply status is unknown. Refresh before retrying.');
            else if (remaining.length) toast.warning('Apply finished; saved changes are still pending.');
            else toast.success('Changes applied');
        } catch (error: any) {
            if (!action.isCurrent()) return;
            setStatusKnown(false);
            const detail = error.response?.data?.detail;
            if (detail && typeof detail === 'object' && !detail.recovery_status) {
                toast.error('Service operation refused', { description: serviceRefusalMessage(detail, error.message) });
                return;
            }
            if (detail && typeof detail === 'object') {
                const recovered = detail.recovery_status === 'recovered' || (
                    detail.recovery_status === 'not_needed' && detail.service_available
                );
                const description = recovered
                    ? `${detail.message || 'Changes were not applied.'} The previous service is running; you can correct the setting and retry.`
                    : `${detail.message || 'Changes were not applied.'} Automatic recovery did not complete; check the container status before retrying.`;
                if (recovered) {
                    toast.warning('Changes not applied; service remains available', { description });
                } else {
                    toast.error('Failed to apply changes', { description });
                }
            } else {
                toast.error('Failed to apply changes', { description: detail || error.message });
            }
        } finally {
            if (action.isCurrent()) setRestartingEngine(false);
            action.finish();
        }
    };

    const testAriConnection = async () => {
        const action = startOperation();
        if (!action) return;
        setAriTesting(true);
        setAriTestResult(null);
        
        try {
            const response = await axios.post('/api/system/test-ari', {
                host: env['ASTERISK_HOST'] || '127.0.0.1',
                port: parseInt(env['ASTERISK_ARI_PORT'] || '8088'),
                username: env['ASTERISK_ARI_USERNAME'] || '',
                ...(secretChanges.ASTERISK_ARI_PASSWORD !== undefined && { password: secretChanges.ASTERISK_ARI_PASSWORD }),
                scheme: env.ASTERISK_ARI_SCHEME || (env.ASTERISK_ARI_WEBSOCKET_SCHEME === 'wss' ? 'https' : 'http'),
                ssl_verify: env['ASTERISK_ARI_SSL_VERIFY'] !== 'false'
            }, {
                headers: { Authorization: `Bearer ${token}` }
            });
            
            if (action.isCurrent()) setAriTestResult(response.data);
        } catch (err: any) {
            if (!action.isCurrent()) return;
            setAriTestResult({
                success: false,
                error: err.response?.data?.detail || 'Failed to test connection'
            });
        } finally {
            if (action.isCurrent()) setAriTesting(false);
            action.finish();
        }
    };

    const testSmtp = async () => {
        const toEmail = (smtpTestTo || '').trim();
        if (!toEmail) {
            toast.error('Enter a recipient email for the SMTP test.');
            return;
        }
        const action = startOperation();
        if (!action) return;
        setSmtpTesting(true);
        setSmtpTestResult(null);
        try {
            const res = await axios.post('/api/config/env/smtp/test', {
                to_email: toEmail,
                from_email: (env['SMTP_USERNAME'] || '').trim() || undefined,
                smtp_host: (env['SMTP_HOST'] || '').trim() || undefined,
                smtp_port: (env['SMTP_PORT'] || '').trim() || undefined,
                smtp_username: (env['SMTP_USERNAME'] || '').trim() || undefined,
                ...(secretChanges.SMTP_PASSWORD !== undefined && { smtp_password: secretChanges.SMTP_PASSWORD }),
                smtp_tls_mode: (env['SMTP_TLS_MODE'] || '').trim() || undefined,
                smtp_tls_verify: isTrue(env['SMTP_TLS_VERIFY'] || 'true'),
                smtp_timeout_seconds: (env['SMTP_TIMEOUT_SECONDS'] || '').trim() || undefined,
            }, {
                headers: { Authorization: `Bearer ${token}` }
            });
            if (action.isCurrent()) setSmtpTestResult({ success: true, message: res.data?.message || 'Test email accepted by SMTP server.' });
        } catch (err: any) {
            if (!action.isCurrent()) return;
            setSmtpTestResult({
                success: false,
                error: serviceRefusalMessage(err.response?.data?.detail, err.message) || 'SMTP test failed'
            });
        } finally {
            if (action.isCurrent()) setSmtpTesting(false);
            action.finish();
        }
    };

    const runSetupWizard = async () => {
        const action = startOperation();
        if (!action) return;
        try {
            const confirmed = await confirm({
                title: 'Run Setup Wizard?',
                description: 'Warning: Running the Setup Wizard will overwrite your current configuration.',
                confirmText: 'Continue', variant: 'destructive',
            });
            if (confirmed && action.isCurrent()) window.location.href = '/wizard';
        } finally { action.finish(); }
    };

    const renderSecretInput = (label: string, name: string, placeholder?: string, tooltip?: string) => Object.prototype.hasOwnProperty.call(providerFields,name) ? (
        <Link className="text-primary underline" to="/providers">{label} — Managed on Providers</Link>
    ) : (
        <ProviderSecretInput key={name} name={name} label={label} tooltip={tooltip} placeholder={placeholder}
            value={secretChanges[name] ?? { set: hasEnvValue(savedEnv[name]) }}
            onChange={value => {
                if (!operation.current) form.setValue(previous => ({...previous, secrets:{...previous.secrets,[name]:value}}));
            }} />
    );

    if (loading) return <div className="p-8 text-center text-muted-foreground">Loading environment variables...</div>;

    if (error) return (
        <div className="p-8 text-center text-destructive">
            <AlertTriangle className="w-8 h-8 mx-auto mb-4" />
            <h3 className="text-lg font-semibold">Error Loading Configuration</h3>
            <p className="mt-2">{error}</p>
            <button
                onClick={refreshAll}
                className="mt-4 px-4 py-2 bg-primary text-primary-foreground rounded-md hover:bg-primary/90"
            >
                Retry
            </button>
        </div>
    );

    // Define known keys to exclude from "Other Variables"
    const knownKeys = [
        // AI Engine - Asterisk
        'ASTERISK_HOST', 'ASTERISK_ARI_USERNAME',
        'ASTERISK_ARI_PORT', 'ASTERISK_ARI_SCHEME', 'ASTERISK_ARI_WEBSOCKET_SCHEME', 'ASTERISK_ARI_SSL_VERIFY',
        'ASTERISK_APP_NAME', 'AST_MEDIA_DIR',
        // AI Engine - Diagnostics
        'DIAG_ENABLE_TAPS', 'DIAG_TAP_PRE_SECS', 'DIAG_TAP_POST_SECS', 'DIAG_TAP_OUTPUT_DIR',
        'DIAG_EGRESS_SWAP_MODE', 'DIAG_EGRESS_FORCE_MULAW', 'DIAG_ATTACK_MS',
        // AI Engine - Logging
        'LOG_LEVEL', 'LOG_FORMAT', 'LOG_COLOR', 'LOG_SHOW_TRACEBACKS',
        'STREAMING_LOG_LEVEL', 'LOG_TO_FILE', 'LOG_FILE_PATH',
        // AI Engine - Local AI Connection
        'LOCAL_WS_URL', 'LOCAL_WS_CONNECT_TIMEOUT', 'LOCAL_WS_RESPONSE_TIMEOUT', 'LOCAL_WS_CHUNK_MS',
        // AI Engine - Health Endpoint
        'HEALTH_BIND_HOST', 'HEALTH_BIND_PORT',
        // AI Engine - NAT/Hybrid Network
        'AUDIOSOCKET_ADVERTISE_HOST', 'EXTERNAL_MEDIA_ADVERTISE_HOST',
        // AI Engine - API Keys
        'ELEVENLABS_AGENT_ID',
        'GOOGLE_CLOUD_PROJECT', 'GOOGLE_CLOUD_LOCATION',
        // Email (SMTP)
        'SMTP_HOST', 'SMTP_PORT', 'SMTP_USERNAME', 'SMTP_TLS_MODE', 'SMTP_TLS_VERIFY',
        'SMTP_TIMEOUT_SECONDS',
        // Local AI Server - Bind
        'LOCAL_WS_HOST', 'LOCAL_WS_PORT',
        // Local AI Server - Logging
        'LOCAL_LOG_LEVEL', 'LOCAL_DEBUG',
        // Local AI Server - Runtime
        'LOCAL_AI_MODE',
        // Local AI Server - STT backends
        'LOCAL_STT_BACKEND', 'LOCAL_STT_MODEL_PATH', 'LOCAL_STT_IDLE_MS', 'LOCAL_STT_IDLE_TIMEOUT_MS',
        'LOCAL_STT_SEGMENT_ENERGY_THRESHOLD', 'LOCAL_STT_SEGMENT_PREROLL_MS', 'LOCAL_STT_SEGMENT_MIN_MS',
        'LOCAL_STT_SEGMENT_SILENCE_MS', 'LOCAL_STT_SEGMENT_MAX_MS',
        'KROKO_URL', 'KROKO_LANGUAGE', 'KROKO_EMBEDDED', 'KROKO_MODEL_PATH', 'KROKO_PORT',
        'SHERPA_MODEL_PATH',
        'FASTER_WHISPER_MODEL', 'FASTER_WHISPER_DEVICE', 'FASTER_WHISPER_COMPUTE_TYPE', 'FASTER_WHISPER_LANGUAGE',
        'WHISPER_CPP_MODEL_PATH', 'WHISPER_CPP_LANGUAGE', 'LOCAL_WHISPER_CPP_MODEL_PATH',
        // Local AI Server - TTS backends
        'LOCAL_TTS_BACKEND', 'LOCAL_TTS_MODEL_PATH',
        'KOKORO_VOICE', 'KOKORO_LANG', 'KOKORO_MODEL_PATH', 'KOKORO_MODE', 'KOKORO_API_BASE_URL', 'KOKORO_API_MODEL',
        'MELOTTS_VOICE', 'MELOTTS_DEVICE', 'MELOTTS_SPEED',
        // Local AI Server - LLM
        'LOCAL_LLM_BACKEND', 'LOCAL_LLM_BASE_URL', 'LOCAL_LLM_MODEL',
        'LOCAL_LLM_MODEL_PATH', 'LOCAL_LLM_THREADS',
        'LOCAL_LLM_CONTEXT', 'LOCAL_LLM_BATCH', 'LOCAL_LLM_MAX_TOKENS', 'LOCAL_LLM_TEMPERATURE', 'LOCAL_LLM_INFER_TIMEOUT_SEC',
        'LOCAL_LLM_GPU_LAYERS', 'LOCAL_LLM_GPU_LAYERS_AUTO_DEFAULT', 'LOCAL_LLM_TOP_P', 'LOCAL_LLM_REPEAT_PENALTY',
        'LOCAL_LLM_USE_MLOCK', 'LOCAL_LLM_SYSTEM_PROMPT', 'LOCAL_LLM_STOP_TOKENS', 'LOCAL_TOOL_GATEWAY_ENABLED',
        // System - General
        'TZ', 'UVICORN_HOST', 'UVICORN_PORT',
        'HEALTH_CHECK_LOCAL_AI_URL', 'HEALTH_CHECK_AI_ENGINE_URL',
        // System - Container Permissions
        'ASTERISK_UID', 'ASTERISK_GID', 'DOCKER_GID',
        // System - Call History
        'CALL_HISTORY_ENABLED', 'CALL_HISTORY_RETENTION_DAYS', 'CALL_HISTORY_DB_PATH', 'CALL_HISTORY_TOOL_REDACTION_MODE',
        'AAVA_EXPORT_ENABLED', 'AAVA_EXPORT_TABLE_PREFIX', 'AAVA_EXPORT_TRANSCRIPTS', 'AAVA_EXPORT_NUMBERS',
        // System - Outbound Campaign
        'AAVA_OUTBOUND_EXTENSION_IDENTITY', 'AAVA_OUTBOUND_AMD_CONTEXT', 'AAVA_MEDIA_DIR', 'AAVA_VM_UPLOAD_MAX_BYTES',
        'AAVA_OUTBOUND_PBX_TYPE', 'AAVA_OUTBOUND_DIAL_CONTEXT', 'AAVA_OUTBOUND_DIAL_PREFIX', 'AAVA_OUTBOUND_CHANNEL_TECH',
        'VICIDIAL_API_USER',
        // System - Docker Build Settings (build-time ARGs, require rebuild)
        'INCLUDE_VOSK', 'INCLUDE_SHERPA', 'INCLUDE_FASTER_WHISPER',
        'INCLUDE_PIPER', 'INCLUDE_KOKORO', 'INCLUDE_MELOTTS', 'INCLUDE_LLAMA', 'INCLUDE_KROKO_EMBEDDED',
        // Hidden/Internal (added to suppress from Other)
        'COMPOSE_PROJECT_NAME', 'GREETING', 'AI_GREETING', 'AI_NAME', 'AI_ROLE', 'HOST_PROJECT_ROOT', 'PROJECT_ROOT', 'GPU_AVAILABLE', 'INCLUDE_WHISPER_CPP',
        // Deprecated/Legacy
        'CARTESIA_API_KEY', 'LOCAL_FASTER_WHISPER_COMPUTE',
        // Local AI Server - Sherpa offline/VAD
        'SHERPA_MODEL_TYPE', 'SHERPA_VAD_MODEL_PATH', 'SHERPA_VAD_THRESHOLD',
        'SHERPA_VAD_MIN_SILENCE_MS', 'SHERPA_VAD_MIN_SPEECH_MS', 'SHERPA_OFFLINE_PREROLL_MS',
        'SHERPA_OFFLINE_DEBUG_SEGMENTS', 'SHERPA_SENSE_VOICE_LANGUAGE', 'SHERPA_SENSE_VOICE_USE_ITN',
        // Local AI Server - Tone STT
        'TONE_MODEL_PATH', 'TONE_DECODER_TYPE', 'TONE_KENLM_PATH', 'INCLUDE_TONE',
        // Local AI Server - Silero TTS
        'INCLUDE_SILERO', 'SILERO_SPEAKER', 'SILERO_LANGUAGE', 'SILERO_MODEL_ID',
        'SILERO_SAMPLE_RATE', 'SILERO_MODEL_PATH'
    ];
    const otherSettings = Object.keys(savedEnv).filter(key =>
        !Object.prototype.hasOwnProperty.call(localPrompting,key) && !Object.prototype.hasOwnProperty.call(providerFields,key) && !Object.prototype.hasOwnProperty.call(ariFields,key) && !Object.values(ariAliases).includes(key) && !managedSecretKeys.has(key) && (!knownKeys.includes(key) || isSecretMarker(savedEnv[key]))
    );
    // Helper to check boolean values (handles 'true', '1', 'on', etc.)
    const isTrue = (val: string | undefined) => {
        if (!val) return false;
        const v = val.toLowerCase();
        return v === 'true' || v === '1' || v === 'on' || v === 'yes';
    };

    const logFilePath = (env['LOG_FILE_PATH'] || '').trim();
    const defaultContainerMediaPrefix = '/mnt/asterisk_media/';
    const hostLogPathHint = logFilePath.startsWith(defaultContainerMediaPrefix)
        ? `./asterisk_media/${logFilePath.slice(defaultContainerMediaPrefix.length)}`
        : './asterisk_media/ai-engine.log';
    const logFilePathTooltip = logFilePath.startsWith(defaultContainerMediaPrefix) || !logFilePath
        ? `This is a path inside the ai_engine container. With the default docker-compose mount (./asterisk_media → /mnt/asterisk_media), the host file is ${hostLogPathHint}. You can confirm mounts in Admin → Docker Services.`
        : 'This is a path inside the ai_engine container. To find the host file location, confirm the ai_engine mounts in Admin → Docker Services.';

    return (
        <fieldset disabled={operationBusy} className="min-w-0 space-y-6" aria-busy={operationBusy}>
            <PageHeader title="Environment" readiness={{ label: 'Changes to environment variables require a service restart',
                facts: ['Asterisk: managed on Asterisk', 'Provider keys: managed on Providers'] }} actions={<>
                    <Button variant="secondary" size="sm" onClick={runSetupWizard}>Setup wizard</Button>
                    <Button variant="secondary" size="sm" onClick={refreshAll}>Refresh</Button>
                    <SaveBar dirty={form.dirty} saving={form.saving} disabled={operationBusy} error={form.error}
                        lastResult={form.lastResult} onSave={form.save} onReset={form.reset}/>
                    <Button size="sm" onClick={() => handleApplyChanges(false)} loading={restartingEngine}
                        disabled={operationBusy || !statusKnown || applyPlan.length === 0}>
                        {restartingEngine ? 'Applying...' : 'Apply changes'}
                    </Button>
                </>}/>

            {!statusKnown && <p role="status" className="text-sm text-muted-foreground">Apply status is unknown. Refresh to check which saved changes still need applying.</p>}

            {pendingEnv?.pending && pendingEnv.variables.length > 0 ? (
                <section aria-label="Saved changes not applied" className="space-y-2 rounded-lg border border-dashed border-brand-text/60 px-4 py-2.5 text-sm">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <p className="min-w-0">
                            <span className="font-medium text-brand-text">{`${pendingEnv.count} ${pendingEnv.count === 1 ? 'variable' : 'variables'} saved, not applied:`}</span>
                            {` ${pendingEnv.variables.slice(0, 3).map(v => v.name).join(', ')}${pendingEnv.variables.length > 3 ? `, +${pendingEnv.variables.length - 3}` : ''}. `}
                            {`The running ${(pendingEnv.containers_to_restart.length ? pendingEnv.containers_to_restart : ['ai_engine']).map(c => CONTAINER_NAMES[c] || c).join(', ')} still ${pendingEnv.containers_to_restart.length > 1 ? 'use' : 'uses'} the previous values.`}
                        </p>
                        <div className="flex items-center gap-2 whitespace-nowrap">
                            <Button variant="secondary" size="sm" aria-expanded={showDifferences} onClick={() => setShowDifferences(open => !open)}>
                                {showDifferences ? 'Hide differences' : 'Show differences'}
                            </Button>
                            <Button size="sm" onClick={() => handleApplyChanges(false)} disabled={operationBusy || !statusKnown || applyPlan.length === 0}>Apply changes</Button>
                        </div>
                    </div>
                    {showDifferences && <table className="w-full text-xs">
                        <thead className="text-left text-muted-foreground"><tr><th className="py-1 font-medium">Variable</th><th className="py-1 font-medium">Container</th><th className="py-1 font-medium">Difference</th></tr></thead>
                        <tbody>{pendingEnv.variables.map(variable => <tr key={variable.name} className="border-t border-border">
                            <td className="py-1 font-mono">{variable.name}</td>
                            <td className="py-1">{variable.containers.map(c => CONTAINER_NAMES[c] || c).join(', ')}</td>
                            <td className="py-1">{variable.change === 'added' ? 'Saved, not in the running container' : variable.change === 'removed' ? 'Removed, still in the running container' : 'Saved differs from running'}</td>
                        </tr>)}</tbody>
                    </table>}
                </section>
            ) : pendingRestart && applyPlan.length > 0 ? (
                <p role="status" className="text-sm text-muted-foreground">{`Pending changes require restart of: ${Array.from(new Set(applyPlan.map((p) => p.service))).sort().join(', ')}`}</p>
            ) : null}

            {/* Tab Navigation */}
            <div className="border-b border-border">
                <div role="tablist" aria-label="Environment sections" className="flex space-x-1">
                    {([['ai-engine', 'AI Engine'], ['local-ai', 'Local AI Server'], ['system', 'System']] as const).map(([id, label]) => (
                        <button
                            key={id}
                            type="button"
                            role="tab"
                            aria-selected={activeTab === id}
                            onClick={() => handleTabChange(id)}
                            className={`px-4 py-2.5 text-sm font-medium border-b-2 transition-colors ${
                                activeTab === id
                                    ? 'border-primary text-primary'
                                    : 'border-transparent text-muted-foreground hover:text-foreground hover:border-border'
                            }`}
                        >
                            {label}
                        </button>
                    ))}
                </div>
            </div>

            <SectionChips key={activeTab} sections={ENV_CHIPS[activeTab].filter(chip => chip.id !== 'env-other' || otherSettings.length > 0)} />

            {/* ===== AI ENGINE TAB ===== */}
            {activeTab === 'ai-engine' && (
                <>
                    {/* Asterisk Settings */}
                    <ConfigSection id="env-asterisk" title="Asterisk settings" description="Connection details for the Asterisk server.">
                <ConfigCard>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                        {Object.entries(ariFields).map(([key,label])=>{const value=savedEnv[ariStorageKey(key,savedEnv)];return <ManagedField key={key} label={label} to="/asterisk" place="Asterisk"
                            value={key==='ASTERISK_ARI_PASSWORD' || isSecretMarker(value) ? (hasEnvValue(value) ? 'Set' : 'Not set') : envString(value) || (key==='ASTERISK_ARI_PORT' ? '8088 (default)' : 'Not set')}/>;})}
                        <FormSelect
                            label="WebSocket Scheme"
                            value={env['ASTERISK_ARI_WEBSOCKET_SCHEME'] || 'ws'}
                            onChange={(e) => {
                                const wsScheme = e.target.value;
                                updateEnv('ASTERISK_ARI_WEBSOCKET_SCHEME', wsScheme);
                                // Sync HTTP scheme: wss requires https, ws uses http
                                updateEnv('ASTERISK_ARI_SCHEME', wsScheme === 'wss' ? 'https' : 'http');
                            }}
                            options={[
                                { value: 'ws', label: 'WS (Unencrypted)' },
                                { value: 'wss', label: 'WSS (Encrypted)' },
                            ]}
                        />
                        {env['ASTERISK_ARI_WEBSOCKET_SCHEME'] === 'wss' && (
                            <label className="flex cursor-pointer items-center justify-between gap-4 rounded-lg border border-border px-3 py-2.5">
                                <Toggle className="order-last"
                                    checked={env['ASTERISK_ARI_SSL_VERIFY'] !== 'false'}
                                    onChange={(e) => updateEnv('ASTERISK_ARI_SSL_VERIFY', e.target.checked ? 'true' : 'false')}
                                />
                                <span className="min-w-0">
                                    <span className="flex items-center gap-1 text-sm font-medium">Verify SSL certificate<HelpTooltip content="Check the Asterisk server's certificate. Turn off only for self-signed certificates on a trusted network." ariaLabel="Verify SSL certificate help" /></span>
                                    <span className="block text-xs text-muted-foreground">Turn off for self-signed certificates or IP/hostname mismatches</span>
                                </span>
                            </label>
                        )}
                        <FormInput
                            label="Stasis App Name"
                            value={env['ASTERISK_APP_NAME'] || 'asterisk-ai-voice-agent'}
                            onChange={(e) => updateEnv('ASTERISK_APP_NAME', e.target.value)}
                            tooltip="Name of the Stasis application registered with Asterisk ARI."
                        />
                        <FormInput
                            label="Media Directory"
                            value={env['AST_MEDIA_DIR'] || '/mnt/asterisk_media/ai-generated'}
                            onChange={(e) => updateEnv('AST_MEDIA_DIR', e.target.value)}
                            tooltip="Directory for AI-generated audio files (playback fallback)."
                        />
                    </div>
                    
                    {/* Test Connection Button */}
                    <div className="mt-6 pt-4 border-t">
                        <div className="flex items-center gap-4">
                            <button
                                type="button"
                                onClick={testAriConnection}
                                disabled={ariTesting}
                                className="inline-flex items-center rounded-lg border border-border bg-surface-1 px-3 py-2 text-sm font-medium hover:bg-surface-2 disabled:opacity-50"
                            >
                                {ariTesting ? (
                                    <>
                                        <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                                        Testing...
                                    </>
                                ) : (
                                    'Test connection'
                                )}
                            </button>
                            
                            {ariTestResult && (
                                <div className={`flex items-center gap-2 text-sm ${ariTestResult.success ? 'text-green-600' : 'text-red-600'}`}>
                                    {ariTestResult.success ? (
                                        <>
                                            <CheckCircle className="w-4 h-4" />
                                            <span>{ariTestResult.message}</span>
                                            {ariTestResult.asterisk_version && (
                                                <span className="text-muted-foreground ml-2">
                                                    (Asterisk {ariTestResult.asterisk_version})
                                                </span>
                                            )}
                                        </>
                                    ) : (
                                        <>
                                            <XCircle className="w-4 h-4" />
                                            <span>{ariTestResult.error}</span>
                                        </>
                                    )}
                                </div>
                            )}
                        </div>
                    </div>
                    </ConfigCard>
                    </ConfigSection>

                    {/* Cloud Provider API Keys */}
                    <ConfigSection id="env-keys" title="Cloud provider API keys" description="API keys for cloud AI services used by AI Engine.">
                <ConfigCard>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">






                        <ul aria-label="Cloud provider API keys" className="divide-y divide-border rounded-lg border border-border md:col-span-2">
                        {Object.entries(providerFields).map(([key,label])=><li key={key} className="flex flex-wrap items-start gap-3 px-3 py-2.5">
                            <KeyRound aria-hidden="true" className="mt-0.5 h-4 w-4 flex-none text-muted-foreground"/>
                            <div className="min-w-0 flex-1">
                                <div className="text-sm font-medium">{label}</div>
                                <div className="text-xs text-muted-foreground">
                                    <Link className="hover:underline" to="/providers" aria-label={`${label} — Managed on Providers`}>Managed on Providers</Link>
                                    <ProviderCredentialGuide field={key}/>
                                </div>
                            </div>
                            <StatusBadge tone={hasEnvValue(savedEnv[key]) ? 'completed' : 'neutral'}>{hasEnvValue(savedEnv[key]) ? 'Set' : 'Not set'}</StatusBadge>
                            <Link to="/providers" className="rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-2" aria-label={`Edit ${label} on Providers`}>Edit →</Link>
                        </li>)}
                        </ul>
                        <FormInput
                            label="ElevenLabs Agent ID"
                            value={env['ELEVENLABS_AGENT_ID'] || ''}
                            onChange={(e) => updateEnv('ELEVENLABS_AGENT_ID', e.target.value)}
                            placeholder="agent_..."
                            tooltip="Required for ElevenLabs Conversational AI mode."
                        />

                        {renderSecretInput('Resend API Key', 'RESEND_API_KEY', 're_...')}
                        {renderSecretInput('Google Service Account', 'GOOGLE_APPLICATION_CREDENTIALS', '/path/to/service-account-key.json', 'Path to Google Cloud service account JSON key file. Required for Vertex AI mode.')}
                        <FormInput
                            label="GCP Project ID (Vertex AI)"
                            value={env['GOOGLE_CLOUD_PROJECT'] || ''}
                            onChange={(e) => updateEnv('GOOGLE_CLOUD_PROJECT', e.target.value)}
                            placeholder="my-gcp-project-id"
                            tooltip="Google Cloud project ID. Required when using Vertex AI Live API (use_vertex_ai: true)."
                        />
                        <FormInput
                            label="GCP Location (Vertex AI)"
                            value={env['GOOGLE_CLOUD_LOCATION'] || ''}
                            onChange={(e) => updateEnv('GOOGLE_CLOUD_LOCATION', e.target.value)}
                            placeholder="us-central1"
                            tooltip="Google Cloud region for Vertex AI endpoint. Defaults to us-central1."
                        />
                    </div>
                    </ConfigCard>
                    </ConfigSection>

                    {/* Per-Instance Provider Credentials (multi-tenant audit) */}
                    <ConfigSection id="env-credentials"
                        title="Per-instance provider credentials"
                        description="Status of credential files for each configured full-agent provider instance. Upload and edit on the Providers page."
                    >
                        <ConfigCard>
                            {perInstanceLoading ? (
                                <div className="flex items-center gap-2 text-sm text-muted-foreground p-2">
                                    <Loader2 className="w-4 h-4 animate-spin" />
                                    Loading provider credentials…
                                </div>
                            ) : perInstanceRows.length === 0 ? (
                                <p className="text-sm text-muted-foreground p-2">
                                    No full-agent providers configured yet. Visit{' '}
                                    <Link to="/providers" className="text-primary hover:underline">Providers</Link>{' '}
                                    to add one.
                                </p>
                            ) : (
                                <div className="space-y-2">
                                    {perInstanceRows.map((row) => {
                                        const stateLabel = {
                                            file_uploaded: { text: 'File uploaded', color: 'text-green-700 dark:text-green-400', icon: <CheckCircle className="w-3.5 h-3.5" /> },
                                            configured_file: { text: 'Configured file', color: 'text-green-700 dark:text-green-400', icon: <CheckCircle className="w-3.5 h-3.5" /> },
                                            legacy_shared_file: { text: 'Legacy shared file', color: 'text-blue-700 dark:text-blue-400', icon: <CheckCircle className="w-3.5 h-3.5" /> },
                                            env_var_ref: { text: `env var ${row.envVar}`, color: 'text-blue-700 dark:text-blue-400', icon: <CheckCircle className="w-3.5 h-3.5" /> },
                                            inline_value: { text: 'inline value set', color: 'text-yellow-700 dark:text-yellow-400', icon: <AlertCircle className="w-3.5 h-3.5" /> },
                                            not_configured: { text: 'not configured', color: 'text-red-700 dark:text-red-400', icon: <XCircle className="w-3.5 h-3.5" /> },
                                        }[row.state];
                                        return (
                                            <div
                                                key={`${row.providerKey}.${row.credentialType}`}
                                                className="flex items-center gap-3 p-3 border border-input rounded-md hover:bg-muted/30 transition-colors"
                                            >
                                                <div className="flex-1 min-w-0">
                                                    <div className="flex items-center gap-2 flex-wrap">
                                                        <span className="font-mono text-sm font-medium">{row.providerKey}</span>
                                                        <span className="text-xs text-muted-foreground">({row.kind})</span>
                                                        <span className="text-xs text-muted-foreground">·</span>
                                                        <span className="text-xs">{row.credentialType}</span>
                                                    </div>
                                                    <div className={`flex items-center gap-1 text-xs mt-1 ${stateLabel.color}`}>
                                                        {stateLabel.icon}
                                                        <span>{stateLabel.text}</span>
                                                        {row.path && ['file_uploaded', 'configured_file', 'legacy_shared_file'].includes(row.state) && (
                                                            <span className="text-muted-foreground font-mono truncate ml-2" title={row.path}>
                                                                — {row.path}
                                                            </span>
                                                        )}
                                                    </div>
                                                </div>
                                                <Link
                                                    to="/providers"
                                                    className="text-xs text-primary hover:underline whitespace-nowrap"
                                                    title="Open the Providers page to edit this provider"
                                                >
                                                    Edit →
                                                </Link>
                                            </div>
                                        );
                                    })}
                                    <p className="text-xs text-muted-foreground pt-2">
                                        Files at <code>/app/project/secrets/providers/&lt;key&gt;/api-key</code> override
                                        the env vars above. The Providers page is the source of truth for per-instance edits.
                                    </p>
                                </div>
                            )}
                        </ConfigCard>
                    </ConfigSection>

                    {/* Email Delivery (SMTP) */}
                    <ConfigSection
                        id="env-email"
                        title="Email delivery (SMTP)"
                        description="SMTP settings for sending transcript/summary emails when SMTP is selected as the email provider."
                    >
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="SMTP Host"
                                    value={env['SMTP_HOST'] || ''}
                                    onChange={(e) => updateEnv('SMTP_HOST', e.target.value)}
                                    placeholder="smtp.yourcompany.com"
                                    tooltip="If set, email tools can use SMTP (local mail server) instead of Resend."
                                />
                                <FormInput
                                    label="SMTP Port"
                                    type="number"
                                    value={env['SMTP_PORT'] || ''}
                                    onChange={(e) => updateEnv('SMTP_PORT', e.target.value)}
                                    placeholder="587"
                                    tooltip="587 for STARTTLS, 465 for SMTPS (implicit TLS). Leave blank for defaults."
                                />
                                <FormInput
                                    label="SMTP Username (Optional)"
                                    value={env['SMTP_USERNAME'] || ''}
                                    onChange={(e) => updateEnv('SMTP_USERNAME', e.target.value)}
                                    placeholder="username"
                                />
                                {renderSecretInput('SMTP Password (Optional)', 'SMTP_PASSWORD', 'password')}
                                <FormSelect
                                    label="SMTP TLS Mode"
                                    options={[
                                        { value: 'starttls', label: 'STARTTLS (recommended)' },
                                        { value: 'smtps', label: 'SMTPS (implicit TLS)' },
                                        { value: 'none', label: 'None (not recommended)' },
                                    ]}
                                    value={env['SMTP_TLS_MODE'] || 'starttls'}
                                    onChange={(e) => updateEnv('SMTP_TLS_MODE', e.target.value)}
                                />
                                <FormSwitch
                                    label="Verify TLS Certificates"
                                    checked={isTrue(env['SMTP_TLS_VERIFY'] || 'true')}
                                    onChange={(e) => updateEnv('SMTP_TLS_VERIFY', e.target.checked ? 'true' : 'false')}
                                    description="Disable only for self-signed certs on trusted networks."
                                />
                                <FormInput
                                    label="SMTP Timeout (Seconds)"
                                    type="number"
                                    value={env['SMTP_TIMEOUT_SECONDS'] || ''}
                                    onChange={(e) => updateEnv('SMTP_TIMEOUT_SECONDS', e.target.value)}
                                    placeholder="10"
                                />
                                <div className="md:col-span-2">
                                    <div className="flex flex-col md:flex-row md:items-end gap-3">
                                        <div className="flex-1">
                                            <FormInput
                                                label="Send Test Email To"
                                                value={smtpTestTo}
                                                onChange={(e) => setSmtpTestTo(e.target.value)}
                                                placeholder="you@company.com"
                                                tooltip="Sends a one-off test email using SMTP_* values from the saved .env file."
                                            />
                                        </div>
                                        <button
                                            type="button"
                                            onClick={testSmtp}
                                            disabled={smtpTesting}
                                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
                                            title="Validates SMTP connectivity/auth. For live calls to use SMTP, click Apply changes to recreate ai_engine."
                                        >
                                            {smtpTesting ? (
                                                <>
                                                    <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                                                    Sending...
                                                </>
                                            ) : (
                                                'Send Test Email'
                                            )}
                                        </button>
                                    </div>
                                    <p className="text-xs text-muted-foreground mt-2">
                                        Note: This test uses the values currently shown above. Live calls use the AI Engine container environment. After saving SMTP settings, click “Apply changes” to recreate <code>ai_engine</code>.
                                    </p>
                                    {smtpTestResult && (
                                        <div className={`flex items-center gap-2 text-sm mt-2 ${smtpTestResult.success ? 'text-green-600' : 'text-red-600'}`}>
                                            {smtpTestResult.success ? (
                                                <>
                                                    <CheckCircle className="w-4 h-4" />
                                                    <span>{smtpTestResult.message || 'SMTP test succeeded.'}</span>
                                                </>
                                            ) : (
                                                <>
                                                    <XCircle className="w-4 h-4" />
                                                    <span>{smtpTestResult.error || 'SMTP test failed.'}</span>
                                                </>
                                            )}
                                        </div>
                                    )}
                                </div>
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Health Endpoint */}
                    <ConfigSection id="env-health" title="Health endpoint" description="Settings for the AI Engine health/metrics endpoint.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="Bind Host"
                                    value={env['HEALTH_BIND_HOST'] || '127.0.0.1'}
                                    onChange={(e) => updateEnv('HEALTH_BIND_HOST', e.target.value)}
                                    placeholder="127.0.0.1"
                                    tooltip="Use 0.0.0.0 for remote monitoring access."
                                />
                                <FormInput
                                    label="Bind Port"
                                    type="number"
                                    value={env['HEALTH_BIND_PORT'] || '15000'}
                                    onChange={(e) => updateEnv('HEALTH_BIND_PORT', e.target.value)}
                                    placeholder="15000"
                                />
                                {renderSecretInput('API Token', 'HEALTH_API_TOKEN', 'Required for remote access to sensitive endpoints')}
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* NAT/Hybrid Network */}
                    <ConfigSection id="env-network" title="NAT / hybrid network" description="Use when AI Engine is behind NAT and Asterisk is remote.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="AudioSocket Advertise Host"
                                    value={env['AUDIOSOCKET_ADVERTISE_HOST'] || ''}
                                    onChange={(e) => updateEnv('AUDIOSOCKET_ADVERTISE_HOST', e.target.value)}
                                    placeholder="10.8.0.5"
                                    tooltip="IP address Asterisk can reach for AudioSocket (VPN IP, public IP, LAN IP)."
                                />
                                <FormInput
                                    label="ExternalMedia Advertise Host"
                                    value={env['EXTERNAL_MEDIA_ADVERTISE_HOST'] || ''}
                                    onChange={(e) => updateEnv('EXTERNAL_MEDIA_ADVERTISE_HOST', e.target.value)}
                                    placeholder="10.8.0.5"
                                    tooltip="IP address Asterisk can reach for ExternalMedia RTP."
                                />
                            </div>
                            <p className="text-xs text-muted-foreground mt-3">
                                Leave blank if AI Engine and Asterisk are on the same network.
                            </p>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Local AI Server Connection (Client-side) */}
                    <ConfigSection id="env-local-ai" title="Local AI connection" description="How AI Engine connects to Local AI Server.">
                <ConfigCard>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                        <FormInput
                            label="WebSocket URL"
                            value={env['LOCAL_WS_URL'] || 'ws://local_ai_server:8765'}
                            onChange={(e) => updateEnv('LOCAL_WS_URL', e.target.value)}
                            tooltip="URL ai_engine uses to connect to local_ai_server."
                        />
                        <FormInput
                            label="Connect Timeout (s)"
                            type="number"
                            value={env['LOCAL_WS_CONNECT_TIMEOUT'] || '2.0'}
                            onChange={(e) => updateEnv('LOCAL_WS_CONNECT_TIMEOUT', e.target.value)}
                        />
                        <FormInput
                            label="Response Timeout (s)"
                            type="number"
                            value={env['LOCAL_WS_RESPONSE_TIMEOUT'] || '5.0'}
                            onChange={(e) => updateEnv('LOCAL_WS_RESPONSE_TIMEOUT', e.target.value)}
                        />
                        <FormInput
                            label="Chunk Size (ms)"
                            type="number"
                            value={env['LOCAL_WS_CHUNK_MS'] || '320'}
                            onChange={(e) => updateEnv('LOCAL_WS_CHUNK_MS', e.target.value)}
                        />
                    </div>
                    </ConfigCard>
                    </ConfigSection>

                    {/* Logging Section */}
                    <ConfigSection id="env-logging" title="Logging" description="System logging configuration.">
                <ConfigCard>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                        <FormSelect
                            label="Log Level"
                            value={(env['LOG_LEVEL'] || 'info').toLowerCase()}
                            onChange={(e) => updateEnv('LOG_LEVEL', e.target.value)}
                            options={[
                                { value: 'debug', label: 'Debug' },
                                { value: 'info', label: 'Info' },
                                { value: 'warning', label: 'Warning' },
                                { value: 'error', label: 'Error' },
                            ]}
                        />
                        <FormSelect
                            label="Log Format"
                            value={env['LOG_FORMAT'] || 'console'}
                            onChange={(e) => updateEnv('LOG_FORMAT', e.target.value)}
                            options={[
                                { value: 'console', label: 'Console' },
                                { value: 'json', label: 'JSON' },
                            ]}
                        />
                        <FormSwitch
                            id="log-color"
                            label="Log Color"
                            description="Enable colored log output."
                            checked={isTrue(env['LOG_COLOR'])}
                            onChange={(e) => updateEnv('LOG_COLOR', e.target.checked ? '1' : '0')}
                        />
                        <FormSelect
                            label="Show Tracebacks"
                            value={env['LOG_SHOW_TRACEBACKS'] || 'auto'}
                            onChange={(e) => updateEnv('LOG_SHOW_TRACEBACKS', e.target.value)}
                            options={[
                                { value: 'auto', label: 'Auto' },
                                { value: 'always', label: 'Always' },
                                { value: 'never', label: 'Never' },
                            ]}
                        />
	                        <FormSwitch
	                            id="log-to-file"
	                            label="Log to File"
	                            description="Enable logging to file."
                                tooltip="Writes ai_engine logs to LOG_FILE_PATH (inside the container). If LOG_FILE_PATH is under /mnt/asterisk_media, the file is on the host under ./asterisk_media."
	                            checked={isTrue(env['LOG_TO_FILE'])}
	                            onChange={(e) => {
	                                const enabled = e.target.checked;
	                                updateEnv('LOG_TO_FILE', enabled ? '1' : '0');
	                                // If the user enables file logging but LOG_FILE_PATH is not set,
	                                // auto-populate the standard shared volume location so it persists into .env.
	                                if (enabled && !(env['LOG_FILE_PATH'] || '').trim()) {
	                                    updateEnv('LOG_FILE_PATH', '/mnt/asterisk_media/ai-engine.log');
	                                }
	                            }}
	                        />
	                        <div className="col-span-full">
	                            <FormInput
	                                label="Log File Path"
                                    tooltip={logFilePathTooltip}
	                                value={env['LOG_FILE_PATH'] || ''}
	                                onChange={(e) => updateEnv('LOG_FILE_PATH', e.target.value)}
	                                placeholder="/mnt/asterisk_media/ai-engine.log"
	                            />
	                        </div>
                    </div>
                    </ConfigCard>
                    </ConfigSection>

                    {/* Streaming Logging Section */}
                    <ConfigSection title="Streaming logging" description="Logging settings for streaming operations.">
                        <ConfigCard>
                    <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                        <FormSelect
                            label="Streaming Log Level"
                            value={(env['STREAMING_LOG_LEVEL'] || 'info').toLowerCase()}
                            onChange={(e) => updateEnv('STREAMING_LOG_LEVEL', e.target.value)}
                            options={[
                                { value: 'debug', label: 'Debug' },
                                { value: 'info', label: 'Info' },
                                { value: 'warning', label: 'Warning' },
                                { value: 'error', label: 'Error' },
                            ]}
                        />
                    </div>
                    </ConfigCard>
                    </ConfigSection>

                    {/* Diagnostics */}
                    <ConfigSection id="env-diagnostics" title="Diagnostics" description="Advanced debugging and diagnostic output settings.">
                        <ConfigCard>
                    <div className="space-y-6">
                        <FormSwitch
                            id="diag-enable-taps"
                            label="Enable Diagnostic Taps"
                            description="Save audio streams to disk for debugging."
                            checked={isTrue(env['DIAG_ENABLE_TAPS'])}
                            onChange={(e) => updateEnv('DIAG_ENABLE_TAPS', String(e.target.checked))}
                        />

                        {isTrue(env['DIAG_ENABLE_TAPS']) && (
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-6 pl-4 border-l-2 border-border ml-2">
                                <FormInput
                                    label="Pre-Event Seconds"
                                    type="number"
                                    value={env['DIAG_TAP_PRE_SECS'] || '1'}
                                    onChange={(e) => updateEnv('DIAG_TAP_PRE_SECS', e.target.value)}
                                />
                                <FormInput
                                    label="Post-Event Seconds"
                                    type="number"
                                    value={env['DIAG_TAP_POST_SECS'] || '1'}
                                    onChange={(e) => updateEnv('DIAG_TAP_POST_SECS', e.target.value)}
                                />
                                <FormInput
                                    label="Output Directory"
                                    value={env['DIAG_TAP_OUTPUT_DIR'] || '/tmp/ai-engine-taps'}
                                    onChange={(e) => updateEnv('DIAG_TAP_OUTPUT_DIR', e.target.value)}
                                />
                                <FormSelect
                                    label="Egress Swap Mode"
                                    value={env['DIAG_EGRESS_SWAP_MODE'] || 'none'}
                                    onChange={(e) => updateEnv('DIAG_EGRESS_SWAP_MODE', e.target.value)}
                                    options={[
                                        { value: 'none', label: 'None (Normal)' },
                                        { value: 'swap', label: 'Swap Channels' },
                                        { value: 'left_only', label: 'Left Channel Only' },
                                        { value: 'right_only', label: 'Right Channel Only' }
                                    ]}
                                />
                                <FormSwitch
                                    id="diag-egress-force-mulaw"
                                    label="Force MuLaw"
                                    description="Force MuLaw encoding for egress."
                                    checked={isTrue(env['DIAG_EGRESS_FORCE_MULAW'])}
                                    onChange={(e) => updateEnv('DIAG_EGRESS_FORCE_MULAW', String(e.target.checked))}
                                />
                                <FormInput
                                    label="Attack MS"
                                    type="number"
                                    value={env['DIAG_ATTACK_MS'] || '0'}
                                    onChange={(e) => updateEnv('DIAG_ATTACK_MS', e.target.value)}
                                />
                            </div>
                        )}
                        </div>
                        </ConfigCard>
                    </ConfigSection>
                </>
            )}

            {/* ===== LOCAL AI SERVER TAB ===== */}
            {activeTab === 'local-ai' && (
                <>
                    {/* Server Bind Settings */}
                    <ConfigSection id="env-server-bind" title="Server bind settings" description="How Local AI Server listens for connections.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="Bind Host"
                                    value={env['LOCAL_WS_HOST'] || '0.0.0.0'}
                                    onChange={(e) => updateEnv('LOCAL_WS_HOST', e.target.value)}
                                    tooltip="Address local_ai_server binds to (default 0.0.0.0 for all interfaces)."
                                />
                                <FormInput
                                    label="Bind Port"
                                    type="number"
                                    value={env['LOCAL_WS_PORT'] || '8765'}
                                    onChange={(e) => updateEnv('LOCAL_WS_PORT', e.target.value)}
                                    tooltip="Port local_ai_server listens on."
                                />
                                {renderSecretInput('Auth Token (optional)', 'LOCAL_WS_AUTH_TOKEN', undefined, 'If set, local_ai_server requires an auth handshake.')}
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Runtime & Logging */}
                    <ConfigSection id="env-runtime" title="Runtime & logging" description="Server mode and logging configuration.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormSelect
                                    label="Runtime Mode"
                                    value={env['LOCAL_AI_MODE'] || 'full'}
                                    onChange={(e) => updateEnv('LOCAL_AI_MODE', e.target.value)}
                                    options={[
                                        { value: 'full', label: 'Full (Preload STT + LLM + TTS)' },
                                        { value: 'minimal', label: 'Minimal (Skip LLM preload)' },
                                    ]}
                                    tooltip="Use minimal for faster startup and lower memory when LLM is not needed."
                                />
                                <FormSelect
                                    label="Log Level"
                                    value={(env['LOCAL_LOG_LEVEL'] || 'INFO').toUpperCase()}
                                    onChange={(e) => updateEnv('LOCAL_LOG_LEVEL', e.target.value)}
                                    options={[
                                        { value: 'DEBUG', label: 'Debug' },
                                        { value: 'INFO', label: 'Info' },
                                        { value: 'WARNING', label: 'Warning' },
                                        { value: 'ERROR', label: 'Error' },
                                    ]}
                                />
                                <FormSwitch
                                    id="local-debug"
                                    label="Verbose Audio Debug"
                                    description="Enable detailed audio processing logs (high volume)."
                                    checked={isTrue(env['LOCAL_DEBUG'])}
                                    onChange={(e) => updateEnv('LOCAL_DEBUG', e.target.checked ? '1' : '0')}
                                />
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* STT Backend Settings */}
                    <ConfigSection id="env-stt" title="STT (speech-to-text)" description="Speech recognition model and backend settings.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                        <FormSelect
                            label="STT Backend"
                            value={sttBackend}
                            onChange={(e) => updateEnv('LOCAL_STT_BACKEND', e.target.value)}
                            options={[
                                { value: 'vosk', label: 'Vosk (Local)' },
                                { value: 'kroko', label: 'Kroko (Cloud/Embedded)' },
                                { value: 'sherpa', label: 'Sherpa-ONNX (Local)' },
                                { value: 'tone', label: `T-one${localCaps && !localCaps.stt?.tone?.available ? ' (requires rebuild)' : ''}` },
                                { value: 'faster_whisper', label: `Faster Whisper${localCaps && !localCaps.stt?.faster_whisper?.available ? ' (requires rebuild)' : ''}` },
                                { value: 'whisper_cpp', label: `Whisper.cpp (GGML)${localCaps && !localCaps.stt?.whisper_cpp?.available ? ' (requires rebuild)' : ''}` },
                            ]}
                            tooltip="Choose the speech recognition engine used by Local AI Server."
                        />
                        <FormInput
                            label="Idle Timeout (ms)"
                            type="number"
                            value={env['LOCAL_STT_IDLE_MS'] || env['LOCAL_STT_IDLE_TIMEOUT_MS'] || '5000'}
                            onChange={(e) => updateEnv('LOCAL_STT_IDLE_MS', e.target.value)}
                            tooltip="Fallback silence timeout used by idle finalizer (milliseconds)."
                        />

                        {whisperFamilyStt && (
                            <>
                                <FormInput
                                    label="Speech Sensitivity"
                                    type="number"
                                    value={env['LOCAL_STT_SEGMENT_ENERGY_THRESHOLD'] || '1200'}
                                    onChange={(e) => updateEnv('LOCAL_STT_SEGMENT_ENERGY_THRESHOLD', e.target.value)}
                                    tooltip="Energy threshold for speech detection. Lower values hear quieter speech; too low may capture noise/echo."
                                />
                                <FormInput
                                    label="Turn End Delay (ms)"
                                    type="number"
                                    value={env['LOCAL_STT_SEGMENT_SILENCE_MS'] || '500'}
                                    onChange={(e) => updateEnv('LOCAL_STT_SEGMENT_SILENCE_MS', e.target.value)}
                                    tooltip="Silence required before ending an utterance. Lower = faster turns, higher = fewer mid-sentence cuts."
                                />
                                <div className="col-span-full">
                                    <FormSwitch
                                        id="stt-segment-advanced"
                                        label="Show Whisper Segmentation Advanced"
                                        description="Expose preroll, min, and max utterance segmentation controls for faster_whisper/whisper_cpp."
                                        tooltip="Advanced segmentation controls. Increase only when debugging turn cuts or clipping."
                                        checked={showAdvancedSttSegment}
                                        onChange={(e) => setShowAdvancedSttSegment(e.target.checked)}
                                    />
                                </div>
                                {showAdvancedSttSegment && (
                                    <>
                                        <FormInput
                                            label="Segment Preroll (ms)"
                                            type="number"
                                            value={env['LOCAL_STT_SEGMENT_PREROLL_MS'] || '200'}
                                            onChange={(e) => updateEnv('LOCAL_STT_SEGMENT_PREROLL_MS', e.target.value)}
                                            tooltip="Audio retained before speech start to avoid clipping first phonemes."
                                        />
                                        <FormInput
                                            label="Segment Min Duration (ms)"
                                            type="number"
                                            value={env['LOCAL_STT_SEGMENT_MIN_MS'] || '250'}
                                            onChange={(e) => updateEnv('LOCAL_STT_SEGMENT_MIN_MS', e.target.value)}
                                            tooltip="Ignore segments shorter than this to reduce false triggers from clicks/noise."
                                        />
                                        <FormInput
                                            label="Segment Max Duration (ms)"
                                            type="number"
                                            value={env['LOCAL_STT_SEGMENT_MAX_MS'] || '12000'}
                                            onChange={(e) => updateEnv('LOCAL_STT_SEGMENT_MAX_MS', e.target.value)}
                                            tooltip="Force-finalize long utterances at this limit so STT does not wait indefinitely."
                                        />
                                    </>
                                )}
                            </>
                        )}

                        {/* Vosk Settings */}
	                        {sttBackend === 'vosk' && (
	                            <FormInput
	                                label="Vosk Model Path"
	                                value={env['LOCAL_STT_MODEL_PATH'] || '/app/models/stt/vosk-model-en-us-0.22'}
	                                onChange={(e) => updateEnv('LOCAL_STT_MODEL_PATH', e.target.value)}
                                    tooltip="Filesystem path to the Vosk model directory."
	                            />
	                        )}

                        {/* Kroko Settings */}
                        {sttBackend === 'kroko' && (
                            <>
                                <FormSwitch
                                    id="kroko-embedded"
                                    label={`Embedded Mode${localCaps?.stt?.kroko_embedded && !localCaps.stt.kroko_embedded.available ? ' (requires rebuild)' : ''}`}
                                    description={localCaps?.stt?.kroko_embedded && !localCaps.stt.kroko_embedded.available
                                        ? 'Rebuild local_ai_server with INCLUDE_KROKO_EMBEDDED=true to enable.'
                                        : 'Run Kroko locally (requires model download).'}
                                    tooltip="When enabled, STT runs against the local embedded Kroko server instead of the remote Kroko websocket API."
                                    checked={isTrue(env['KROKO_EMBEDDED'])}
                                    onChange={(e) => updateEnv('KROKO_EMBEDDED', String(e.target.checked))}
                                    disabled={localCaps?.stt?.kroko_embedded ? !localCaps.stt.kroko_embedded.available : false}
                                />
                                {isTrue(env['KROKO_EMBEDDED']) ? (
                                    <>
                                        <FormInput
                                            label="Kroko Model Path"
                                            value={env['KROKO_MODEL_PATH'] || '/app/models/stt/kroko'}
                                            onChange={(e) => updateEnv('KROKO_MODEL_PATH', e.target.value)}
                                            tooltip="Path to embedded Kroko model assets inside the local_ai_server container."
                                        />
                                        <FormInput
                                            label="Kroko Port"
                                            type="number"
                                            value={env['KROKO_PORT'] || '6006'}
                                            onChange={(e) => updateEnv('KROKO_PORT', e.target.value)}
                                            tooltip="Local port used by the embedded Kroko websocket server."
                                        />
                                    </>
                                ) : (
                                    <>
                                        <FormInput
                                            label="Kroko URL"
                                            value={env['KROKO_URL'] || 'wss://app.kroko.ai/api/v1/transcripts/streaming'}
                                            onChange={(e) => updateEnv('KROKO_URL', e.target.value)}
                                            tooltip="Remote Kroko websocket endpoint used when Embedded Mode is disabled."
                                        />

                                    </>
                                )}
                                <FormSelect
                                    label="Language"
                                    value={env['KROKO_LANGUAGE'] || 'en-US'}
                                    onChange={(e) => updateEnv('KROKO_LANGUAGE', e.target.value)}
                                    options={[
                                        { value: 'en-US', label: 'English (US)' },
                                        { value: 'en-GB', label: 'English (UK)' },
                                        { value: 'es-ES', label: 'Spanish' },
                                        { value: 'fr-FR', label: 'French' },
                                        { value: 'de-DE', label: 'German' },
                                    ]}
                                    tooltip="Locale hint sent to Kroko STT for better recognition."
                                />
                            </>
                        )}

                        {/* Sherpa Settings */}
                        {sttBackend === 'sherpa' && (
                            <>
                                <FormSelect
                                    label="Sherpa Model Type"
                                    value={env['SHERPA_MODEL_TYPE'] || 'online'}
                                    onChange={(e) => {
                                        const newType = e.target.value;
                                        const oldType = env['SHERPA_MODEL_TYPE'] || 'online';
                                        updateEnv('SHERPA_MODEL_TYPE', newType);
                                        // Reset model path to the new type's default if it still matches the old type's default
                                        const offlineDefault = '/app/models/stt/sherpa-onnx-zipformer-en-2023-06-26';
                                        const onlineDefault = '/app/models/stt/sherpa-onnx-streaming-zipformer-en-2023-06-26';
                                        const currentPath = env['SHERPA_MODEL_PATH'] || (oldType === 'offline' ? offlineDefault : onlineDefault);
                                        if (newType === 'offline' && currentPath === onlineDefault) {
                                            updateEnv('SHERPA_MODEL_PATH', offlineDefault);
                                        } else if (newType === 'online' && currentPath === offlineDefault) {
                                            updateEnv('SHERPA_MODEL_PATH', onlineDefault);
                                        }
                                    }}
                                    options={[
                                        { value: 'online', label: 'Online (Streaming)' },
                                        { value: 'offline', label: 'Offline (VAD-Gated)' },
                                    ]}
                                    tooltip="Offline mode requires a non-streaming Sherpa transducer or a SenseVoice model. Streaming models must stay on online mode."
                                />
                                <FormInput
                                    label="Sherpa Model Path"
                                    value={env['SHERPA_MODEL_PATH'] || ((env['SHERPA_MODEL_TYPE'] || 'online') === 'offline'
                                        ? '/app/models/stt/sherpa-onnx-zipformer-en-2023-06-26'
                                        : '/app/models/stt/sherpa-onnx-streaming-zipformer-en-2023-06-26')}
                                    onChange={(e) => updateEnv('SHERPA_MODEL_PATH', e.target.value)}
                                    tooltip={(env['SHERPA_MODEL_TYPE'] || 'online') === 'offline'
                                        ? 'Path to a non-streaming Sherpa transducer or SenseVoice model directory, such as sherpa-onnx-zipformer-en-2023-06-26.'
                                        : 'Path to a streaming Sherpa model directory.'}
                                />
                                {(env['SHERPA_MODEL_TYPE'] || 'online') === 'offline' && (
                                    <>
                                        <FormInput
                                            label="Sherpa VAD Model Path"
                                            value={env['SHERPA_VAD_MODEL_PATH'] || '/app/models/vad/silero_vad.onnx'}
                                            onChange={(e) => updateEnv('SHERPA_VAD_MODEL_PATH', e.target.value)}
                                            tooltip="Path to the Silero VAD ONNX model used to segment speech before offline decoding."
                                        />
                                        <FormInput
                                            label="Sherpa VAD Threshold"
                                            value={env['SHERPA_VAD_THRESHOLD'] || '0.35'}
                                            onChange={(e) => updateEnv('SHERPA_VAD_THRESHOLD', e.target.value)}
                                            tooltip="Speech sensitivity for Sherpa offline Silero VAD. Lower values hear softer speech earlier but can admit more noise."
                                        />
                                        <FormInput
                                            label="Sherpa Min Silence (ms)"
                                            value={env['SHERPA_VAD_MIN_SILENCE_MS'] || '700'}
                                            onChange={(e) => updateEnv('SHERPA_VAD_MIN_SILENCE_MS', e.target.value)}
                                            tooltip="Silence required before Sherpa offline closes a segment. Higher values reduce short-phrase fragmentation."
                                        />
                                        <FormInput
                                            label="Sherpa Min Speech (ms)"
                                            value={env['SHERPA_VAD_MIN_SPEECH_MS'] || '200'}
                                            onChange={(e) => updateEnv('SHERPA_VAD_MIN_SPEECH_MS', e.target.value)}
                                            tooltip="Minimum voiced duration before Sherpa offline accepts a speech segment."
                                        />
                                        <FormInput
                                            label="Sherpa Offline Preroll (ms)"
                                            value={env['SHERPA_OFFLINE_PREROLL_MS'] || '350'}
                                            onChange={(e) => updateEnv('SHERPA_OFFLINE_PREROLL_MS', e.target.value)}
                                            tooltip="Audio padding retained before VAD start so Sherpa offline does not clip the beginning of utterances."
                                        />
                                        <FormSelect
                                            label="SenseVoice Language"
                                            value={displayedSenseVoiceLanguage}
                                            onChange={(e) => updateEnv('SHERPA_SENSE_VOICE_LANGUAGE', e.target.value)}
                                            options={[
                                                { value: 'auto', label: 'Auto-detect' },
                                                { value: 'zh', label: 'Mandarin (zh)' },
                                                { value: 'en', label: 'English (en)' },
                                                { value: 'ja', label: 'Japanese (ja)' },
                                                { value: 'ko', label: 'Korean (ko)' },
                                                { value: 'yue', label: 'Cantonese (yue)' },
                                            ]}
                                            tooltip="Only used when SHERPA_MODEL_PATH is a SenseVoice model (model.onnx + tokens.txt). Transducer models ignore it."
                                        />
                                        <FormSelect
                                            label="SenseVoice Punctuation (ITN)"
                                            value={['0', 'false', 'no', 'n', 'off'].includes((env['SHERPA_SENSE_VOICE_USE_ITN'] || 'true').trim().toLowerCase()) ? 'false' : 'true'}
                                            onChange={(e) => updateEnv('SHERPA_SENSE_VOICE_USE_ITN', e.target.value)}
                                            options={[
                                                { value: 'true', label: 'On' },
                                                { value: 'false', label: 'Off' },
                                            ]}
                                            tooltip="Inverse text normalization for SenseVoice: punctuation and digits. Transducer models ignore it."
                                        />
                                    </>
                                )}
                            </>
                        )}

                        {sttBackend === 'tone' && (
                            <>
                                <FormInput
                                    label="T-one Model Path"
                                    value={env['TONE_MODEL_PATH'] || '/app/models/stt/t-one'}
                                    onChange={(e) => updateEnv('TONE_MODEL_PATH', e.target.value)}
                                    tooltip="Path to the T-one model directory containing model.onnx."
                                />
                                <FormSelect
                                    label="T-one Decoder"
                                    value={env['TONE_DECODER_TYPE'] || 'beam_search'}
                                    onChange={(e) => updateEnv('TONE_DECODER_TYPE', e.target.value)}
                                    options={[
                                        { value: 'beam_search', label: 'Beam Search' },
                                        { value: 'greedy', label: 'Greedy' },
                                    ]}
                                    tooltip="Beam search uses KenLM and is recommended for Russian quality. Greedy is lighter but less accurate."
                                />
                                {(env['TONE_DECODER_TYPE'] || 'beam_search') === 'beam_search' && (
                                    <FormInput
                                        label="T-one KenLM Path"
                                        value={env['TONE_KENLM_PATH'] || '/app/models/stt/t-one/kenlm.bin'}
                                        onChange={(e) => updateEnv('TONE_KENLM_PATH', e.target.value)}
                                        tooltip="Path to kenlm.bin used for beam search decoding."
                                    />
                                )}
                            </>
                        )}

                        {/* Faster Whisper Settings */}
                        {sttBackend === 'faster_whisper' && (
                            <>
                                <FormSelect
                                    label="Model Size"
                                    value={env['FASTER_WHISPER_MODEL'] || 'base'}
                                    onChange={(e) => updateEnv('FASTER_WHISPER_MODEL', e.target.value)}
                                    options={[
                                        { value: 'tiny.en', label: 'Tiny English (CPU demo)' },
                                        { value: 'tiny', label: 'Tiny (Fastest)' },
                                        { value: 'base', label: 'Base' },
                                        { value: 'small', label: 'Small' },
                                        { value: 'medium', label: 'Medium' },
                                        { value: 'large-v2', label: 'Large v2' },
                                        { value: 'large-v3', label: 'Large v3 (Best)' },
                                    ]}
                                    tooltip="Larger models improve accuracy but increase memory and latency."
                                />
                                <FormSelect
                                    label="Device"
                                    value={env['FASTER_WHISPER_DEVICE'] || 'cpu'}
                                    onChange={(e) => updateEnv('FASTER_WHISPER_DEVICE', e.target.value)}
                                    options={[
                                        { value: 'cpu', label: 'CPU' },
                                        ...(gpuAvailable ? [{ value: 'cuda', label: 'CUDA (GPU)' }] : []),
                                        { value: 'auto', label: 'Auto' },
                                    ]}
                                    tooltip="Inference device for Faster-Whisper."
                                />
                                <FormSelect
                                    label="Compute Type"
                                    value={env['FASTER_WHISPER_COMPUTE_TYPE'] || 'int8'}
                                    onChange={(e) => updateEnv('FASTER_WHISPER_COMPUTE_TYPE', e.target.value)}
                                    options={[
                                        { value: 'int8', label: 'INT8 (Fastest)' },
                                        { value: 'float16', label: 'Float16' },
                                        { value: 'float32', label: 'Float32 (Best)' },
                                    ]}
                                    tooltip="Numerical precision; lower precision is faster with possible quality trade-offs."
                                />
                                <FormInput
                                    label="Language"
                                    value={env['FASTER_WHISPER_LANGUAGE'] || 'en'}
                                    onChange={(e) => updateEnv('FASTER_WHISPER_LANGUAGE', e.target.value)}
                                    placeholder="en"
                                    tooltip="Language code (e.g., en, es, fr, de)"
                                />
                            </>
                        )}

                        {/* Whisper.cpp Settings */}
                        {sttBackend === 'whisper_cpp' && (
                            <>
                                <FormInput
                                    label="Whisper.cpp Model Path"
                                    value={env['WHISPER_CPP_MODEL_PATH'] || env['LOCAL_WHISPER_CPP_MODEL_PATH'] || '/app/models/stt/ggml-base.en.bin'}
                                    onChange={(e) => updateEnv('WHISPER_CPP_MODEL_PATH', e.target.value)}
                                    tooltip="Path to a GGML Whisper model file (e.g., ggml-base.en.bin). Download from Models page."
                                />
                                <FormInput
                                    label="Whisper.cpp Language"
                                    value={env['WHISPER_CPP_LANGUAGE'] || 'en'}
                                    onChange={(e) => updateEnv('WHISPER_CPP_LANGUAGE', e.target.value)}
                                    tooltip="Language hint used by Whisper.cpp (e.g., en, es, fr, de, hi)."
                                />
                            </>
                        )}
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* TTS Backend Settings */}
                    <ConfigSection id="env-tts" title="TTS (text-to-speech)" description="Text-to-speech model and voice settings.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                        <FormSelect
                            label="TTS Backend"
                            value={env['LOCAL_TTS_BACKEND'] || 'piper'}
                            onChange={(e) => updateEnv('LOCAL_TTS_BACKEND', e.target.value)}
                            options={[
                                { value: 'piper', label: 'Piper (Local)' },
                                { value: 'kokoro', label: 'Kokoro (Local, Premium)' },
                                { value: 'melotts', label: `MeloTTS (CPU-Optimized)${localCaps && !localCaps.tts?.melotts?.available ? ' (requires rebuild)' : ''}` },
                            ]}
                            tooltip="Choose which speech synthesis engine generates agent audio."
                        />

                        {/* Piper Settings */}
	                        {(env['LOCAL_TTS_BACKEND'] || 'piper') === 'piper' && (
	                            <FormInput
	                                label="Piper Model Path"
	                                value={env['LOCAL_TTS_MODEL_PATH'] || '/app/models/tts/en_US-lessac-medium.onnx'}
	                                onChange={(e) => updateEnv('LOCAL_TTS_MODEL_PATH', e.target.value)}
                                    tooltip="Filesystem path to the Piper ONNX voice model."
	                            />
	                        )}

	                        {/* Kokoro Settings */}
	                        {env['LOCAL_TTS_BACKEND'] === 'kokoro' && (
	                            <>
	                                <FormSelect
	                                    label="Mode"
	                                    value={kokoroMode}
	                                    onChange={(e) => updateEnv('KOKORO_MODE', e.target.value)}
	                                    options={[
	                                        { value: 'local', label: 'Local (On-Premise)' },
	                                        { value: 'api', label: 'Kokoro Web API (Cloud)' },
	                                        ...(showHfKokoroMode ? [{ value: 'hf', label: 'HuggingFace (Auto-download, Advanced)' }] : []),
	                                    ]}
                                        tooltip="Select local model mode, API mode, or optional HuggingFace mode."
	                                />
	                                <div className="col-span-full">
	                                    <FormSwitch
	                                        id="kokoro-advanced"
	                                        label="Show advanced modes"
	                                        description="Enables HuggingFace auto-download mode. Recommended only if you can tolerate runtime downloads."
	                                        tooltip="Shows optional HF mode. Keep disabled for predictable production behavior."
	                                        checked={showAdvancedKokoro}
	                                        onChange={(e) => setShowAdvancedKokoro(e.target.checked)}
	                                    />
	                                </div>
	                                <FormSelect
	                                    label="Voice"
	                                    value={env['KOKORO_VOICE'] || 'af_heart'}
	                                    onChange={(e) => {
                                            updateEnv('KOKORO_VOICE', e.target.value);
                                            const language = kokoroLanguageForVoice(e.target.value);
                                            if (language) updateEnv('KOKORO_LANG', language);
                                        }}
	                                    options={kokoroVoiceOptions(env['KOKORO_VOICE'] || 'af_heart')}
                                    tooltip="Selecting a stock voice also chooses its phonemizer language. Download the voice files from Models first. Save and recreate Local AI to apply."
                                />
                                <FormSelect
                                    label="Kokoro Language"
                                    value={env['KOKORO_LANG'] || kokoroLanguageForVoice(env['KOKORO_VOICE'] || 'af_heart') || 'a'}
                                    onChange={(e) => updateEnv('KOKORO_LANG', e.target.value)}
                                    options={env['KOKORO_LANG'] && !KOKORO_LANGUAGE_OPTIONS.some(option => option.value === env['KOKORO_LANG'])
                                        ? [{ value: env['KOKORO_LANG'], label: `${env['KOKORO_LANG']} (current)` }, ...KOKORO_LANGUAGE_OPTIONS]
                                        : KOKORO_LANGUAGE_OPTIONS}
                                    tooltip="Phonemizer language. Stock voice selection sets this automatically. Save and recreate Local AI to apply."
                                />
	                                {kokoroMode === 'api' ? (
	                                    <>
	                                        <FormInput
	                                            label="Kokoro Web API Base URL"
	                                            value={env['KOKORO_API_BASE_URL'] || 'https://voice-generator.pages.dev/api/v1'}
	                                            onChange={(e) => updateEnv('KOKORO_API_BASE_URL', e.target.value)}
                                                tooltip="Base URL for OpenAI-compatible Kokoro API endpoint."
	                                        />

                                        <FormInput
                                            label="Kokoro API Model"
                                            value={env['KOKORO_API_MODEL'] || 'model'}
                                            onChange={(e) => updateEnv('KOKORO_API_MODEL', e.target.value)}
                                            tooltip="Model identifier sent to the API /audio/speech request."
                                        />
	                                    </>
	                                ) : kokoroMode === 'hf' ? (
	                                    <div className="text-xs text-muted-foreground">
	                                        HuggingFace mode forces Kokoro to load via the HuggingFace cache in the container and may download
	                                        weights/voices on first use. Rebuilding the container can trigger re-downloads unless the cache is
	                                        persisted; for production, prefer Local mode with downloaded files.
	                                    </div>
	                                ) : (
	                                    <FormInput
	                                        label="Model Path"
	                                        value={env['KOKORO_MODEL_PATH'] || '/app/models/tts/kokoro'}
                                        onChange={(e) => updateEnv('KOKORO_MODEL_PATH', e.target.value)}
                                        tooltip="Path to local Kokoro model files when mode is local."
                                    />
                                )}
                            </>
                        )}

                        {/* MeloTTS Settings */}
                        {env['LOCAL_TTS_BACKEND'] === 'melotts' && (
                            <>
                                <FormSelect
                                    label="Voice"
                                    value={env['MELOTTS_VOICE'] || 'EN-US'}
                                    onChange={(e) => updateEnv('MELOTTS_VOICE', e.target.value)}
                                    options={[
                                        { value: 'EN-US', label: 'American English' },
                                        { value: 'EN-BR', label: 'British English' },
                                        { value: 'EN-AU', label: 'Australian English' },
                                        { value: 'EN-IN', label: 'Indian English' },
                                        { value: 'EN-Default', label: 'Default English' },
                                    ]}
                                    tooltip="Voice profile for MeloTTS output."
                                />
                                <FormSelect
                                    label="Device"
                                    value={env['MELOTTS_DEVICE'] || 'cpu'}
                                    onChange={(e) => updateEnv('MELOTTS_DEVICE', e.target.value)}
                                    options={[
                                        { value: 'cpu', label: 'CPU' },
                                        ...(gpuAvailable ? [{ value: 'cuda', label: 'CUDA (GPU)' }] : []),
                                    ]}
                                    tooltip="Inference device for MeloTTS."
                                />
                                <FormInput
                                    label="Speed"
                                    type="number"
                                    step="0.1"
                                    value={env['MELOTTS_SPEED'] || '1.0'}
                                    onChange={(e) => updateEnv('MELOTTS_SPEED', e.target.value)}
                                    tooltip="Speech speed (1.0 = normal)"
                                />
                            </>
                        )}
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* LLM Settings */}
                    <ConfigSection id="env-llm" title="LLM (large language model)" description="Local language model for pipeline-based processing.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormSelect
                                    label="LLM Backend"
                                    value={(env['LOCAL_LLM_BACKEND'] || 'llama_cpp').trim().toLowerCase()}
                                    onChange={(e) => updateEnv('LOCAL_LLM_BACKEND', e.target.value)}
                                    options={[
                                        { value: 'llama_cpp', label: 'Local GGUF (llama.cpp in Local AI)' },
                                        { value: 'openai_compatible', label: 'Remote OpenAI-compatible server' },
                                    ]}
                                    tooltip="Remote sends Local AI's LLM requests to an external server such as llama.cpp llama-server, so one loaded model can be shared. Recreate Local AI to apply."
                                />
                                {llmRemote && <>
                                    <FormInput
                                        label="LLM Server Base URL"
                                        value={env['LOCAL_LLM_BASE_URL'] || ''}
                                        placeholder="http://127.0.0.1:8081"
                                        onChange={(e) => updateEnv('LOCAL_LLM_BASE_URL', e.target.value)}
                                        tooltip="Address as seen from the local_ai_server container (host networking by default). /v1 is optional."
                                    />
                                    <FormInput
                                        label="LLM Server Model"
                                        value={env['LOCAL_LLM_MODEL'] || ''}
                                        onChange={(e) => updateEnv('LOCAL_LLM_MODEL', e.target.value)}
                                        tooltip="Model id or alias as listed by the server's /v1/models. Empty uses the first one listed."
                                    />
                                    {renderSecretInput('LLM Server API Key (optional)', 'LOCAL_LLM_API_KEY', undefined, 'Sent as a Bearer token if the server requires one.')}
                                </>}
                                <div className="col-span-full">
                                    <FormInput
                                        label="LLM Model Path"
                                        value={env['LOCAL_LLM_MODEL_PATH'] || '/app/models/llm/phi-3-mini-4k-instruct.Q4_K_M.gguf'}
                                        onChange={(e) => updateEnv('LOCAL_LLM_MODEL_PATH', e.target.value)}
                                        tooltip="Path to the GGUF model file loaded by local llama.cpp runtime."
                                    />
                                </div>
                                <FormInput
                                    label="Context Size"
                                    type="number"
                                    value={env['LOCAL_LLM_CONTEXT'] || '4096'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_CONTEXT', e.target.value)}
                                    tooltip="Maximum prompt+history tokens retained in context. Larger values increase VRAM/RAM use."
                                />
                                <FormInput
                                    label="Batch Size"
                                    type="number"
                                    value={env['LOCAL_LLM_BATCH'] || '256'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_BATCH', e.target.value)}
                                    tooltip="Token processing batch size for llama.cpp. Higher may improve throughput but can increase latency spikes."
                                />
                                <FormInput
                                    label="Max Tokens"
                                    type="number"
                                    value={env['LOCAL_LLM_MAX_TOKENS'] || '128'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_MAX_TOKENS', e.target.value)}
                                    tooltip="Maximum new tokens generated per assistant response."
                                />
                                <FormInput
                                    label="Temperature"
                                    type="number"
                                    step="0.1"
                                    value={env['LOCAL_LLM_TEMPERATURE'] || '0.7'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_TEMPERATURE', e.target.value)}
                                    tooltip="Randomness of generation. Lower is more deterministic; higher is more varied."
                                />
                                <FormInput
                                    label="Threads"
                                    type="number"
                                    value={env['LOCAL_LLM_THREADS'] || '4'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_THREADS', e.target.value)}
                                    tooltip="CPU threads used by local inference. Tune to available host cores."
                                />
                                <FormInput
                                    label="Infer Timeout (s)"
                                    type="number"
                                    value={env['LOCAL_LLM_INFER_TIMEOUT_SEC'] || '30'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_INFER_TIMEOUT_SEC', e.target.value)}
                                    tooltip="Hard timeout for one LLM generation request before returning an error."
                                />
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Advanced LLM Settings */}
                    <ConfigSection id="env-advanced-llm" title="Advanced LLM settings" description="GPU acceleration and fine-tuning parameters.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="GPU Layers"
                                    type="number"
                                    value={env['LOCAL_LLM_GPU_LAYERS'] || '0'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_GPU_LAYERS', e.target.value)}
                                    tooltip="0=CPU only, -1=Auto-detect GPU, N=Offload N layers to GPU"
                                />
                                <FormInput
                                    label="Auto GPU Layer Default"
                                    type="number"
                                    value={env['LOCAL_LLM_GPU_LAYERS_AUTO_DEFAULT'] || '35'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_GPU_LAYERS_AUTO_DEFAULT', e.target.value)}
                                    tooltip="Used only when GPU Layers is -1. Controls default layer offload target."
                                />
                                <FormInput
                                    label="Top P"
                                    type="number"
                                    step="0.01"
                                    value={env['LOCAL_LLM_TOP_P'] || '0.85'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_TOP_P', e.target.value)}
                                    tooltip="Nucleus sampling (0.8-0.95)"
                                />
                                <FormInput
                                    label="Repeat Penalty"
                                    type="number"
                                    step="0.01"
                                    value={env['LOCAL_LLM_REPEAT_PENALTY'] || '1.05'}
                                    onChange={(e) => updateEnv('LOCAL_LLM_REPEAT_PENALTY', e.target.value)}
                                    tooltip="Repetition penalty (1.0-1.2)"
                                />
                                <FormSwitch
                                    id="llm-mlock"
                                    label="Lock Model in RAM"
                                    description="Prevent model from being swapped to disk (requires privileges)."
                                    tooltip="Uses mlock where available to reduce paging-induced latency jitter."
                                    checked={isTrue(env['LOCAL_LLM_USE_MLOCK'])}
                                    onChange={(e) => updateEnv('LOCAL_LLM_USE_MLOCK', e.target.checked ? '1' : '0')}
                                />
                                <FormSwitch
                                    id="llm-tool-gateway"
                                    label="Tool Gateway Enabled"
                                    description="Enable server-side normalization and guardrails for local tool-calls."
                                    tooltip="Keeps tool-call payloads normalized and validated before engine execution."
                                    checked={isTrue(env['LOCAL_TOOL_GATEWAY_ENABLED'] || '1')}
                                    onChange={(e) => updateEnv('LOCAL_TOOL_GATEWAY_ENABLED', e.target.checked ? '1' : '0')}
                                />
                                <div className="col-span-full">
                                    <FormLabel
                                        htmlFor="local-llm-system-prompt"
                                        tooltip="Base instruction prepended to all local LLM turns."
                                    >
                                        System Prompt
                                    </FormLabel>
                                    <TextArea
                                        id="local-llm-system-prompt"
                                        className="mt-1.5 min-h-20"
                                        value={env['LOCAL_LLM_SYSTEM_PROMPT'] || ''}
                                        onChange={(e) => updateEnv('LOCAL_LLM_SYSTEM_PROMPT', e.target.value)}
                                        placeholder="You are a helpful AI voice assistant..."
                                    />
                                    <p className="text-xs text-muted-foreground mt-1">
                                        Base system instruction used by local LLM responses.
                                    </p>
                                </div>
                                <div className="col-span-full">
                                    <FormInput
                                        label="Stop Tokens (CSV)"
                                        value={env['LOCAL_LLM_STOP_TOKENS'] || '<|user|>,<|assistant|>,<|end|>'}
                                        onChange={(e) => updateEnv('LOCAL_LLM_STOP_TOKENS', e.target.value)}
                                        tooltip="Comma-separated stop sequences passed to llama.cpp generation."
                                    />
                                </div>
                                {Object.entries(localPrompting).map(([key,label])=>{
                                    const value=savedEnv[key];
                                    return <div key={key} className="col-span-full">
                                        <Link className="text-primary underline" to="/models?tab=runtime">{label} — Managed on Models → Runtime</Link>
                                        <p className="whitespace-pre-wrap break-words text-sm">{isSecretMarker(value) ? (value.set ? 'Set (credential)' : 'Not set') : envString(value) || 'Not set'}</p>
                                    </div>;
                                })}
                            </div>
                        </ConfigCard>
                    </ConfigSection>
                </>
            )}

            {/* ===== SYSTEM TAB ===== */}
            {activeTab === 'system' && (
                <>
                    {/* Time Zone */}
                    <ConfigSection id="env-time-zone" title="Time zone" description="Timezone used for timestamps and scheduling.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="TZ"
                                    tooltip="IANA timezone name (e.g., America/Phoenix). Leave empty for UTC."
                                    value={env['TZ'] || ''}
                                    onChange={(e) => updateEnv('TZ', e.target.value)}
                                    placeholder="America/Phoenix"
                                />
                            </div>
                            <p className="text-xs text-muted-foreground mt-3">
                                <strong>Affects:</strong> AI Engine, Local AI Server, Admin UI
                            </p>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Authentication */}
                    <ConfigSection id="env-auth" title="Authentication" description="Security settings for Admin UI.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                {renderSecretInput('JWT Secret', 'JWT_SECRET', 'Secret key for auth tokens')}
                            </div>
                            <p className="text-xs text-muted-foreground mt-3">
                                Changing JWT Secret will invalidate all active sessions.
                            </p>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Admin UI Server */}
                    <ConfigSection id="env-admin-server" title="Admin UI server" description="Network settings for the Admin UI web server.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="Bind Address"
                                    value={env['UVICORN_HOST'] || '0.0.0.0'}
                                    onChange={(e) => updateEnv('UVICORN_HOST', e.target.value)}
                                    placeholder="0.0.0.0"
                                    tooltip="IP address the Admin UI binds to. Use 0.0.0.0 for all interfaces or 127.0.0.1 for local-only access."
                                />
                                <FormInput
                                    label="Port"
                                    type="number"
                                    value={env['UVICORN_PORT'] || '3003'}
                                    onChange={(e) => updateEnv('UVICORN_PORT', e.target.value)}
                                    placeholder="3003"
                                    tooltip="Port number for the Admin UI. Default is 3003."
                                />
                            </div>
                            <p className="text-xs text-muted-foreground mt-3">
                                <strong>Note:</strong> Changes require Admin UI container restart to take effect.
                            </p>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Health Check URLs */}
                    <ConfigSection id="env-health-urls" title="Health check URLs" description="Internal URLs used for system health monitoring.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="Local AI Health URL"
                                    value={env['HEALTH_CHECK_LOCAL_AI_URL'] || 'ws://local_ai_server:8765'}
                                    onChange={(e) => updateEnv('HEALTH_CHECK_LOCAL_AI_URL', e.target.value)}
                                    placeholder="ws://local_ai_server:8765"
                                />
                                <FormInput
                                    label="AI Engine Health URL"
                                    value={env['HEALTH_CHECK_AI_ENGINE_URL'] || 'http://ai_engine:15000/health'}
                                    onChange={(e) => updateEnv('HEALTH_CHECK_AI_ENGINE_URL', e.target.value)}
                                    placeholder="http://ai_engine:15000/health"
                                />
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Call History */}
                    <div id="call-history-privacy" className="scroll-mt-6">
                        <ConfigSection id="env-call-history" title="Call history" description="Settings for call history persistence, privacy, and retention.">
                            <ConfigCard>
                                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                    <FormSwitch
                                        id="call-history-enabled"
                                        label="Enable Call History"
                                        description="Record call history for debugging and analytics."
                                        checked={isTrue(env['CALL_HISTORY_ENABLED'])}
                                        onChange={(e) => updateEnv('CALL_HISTORY_ENABLED', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormInput
                                        label="Retention Days"
                                        type="number"
                                        value={env['CALL_HISTORY_RETENTION_DAYS'] || '0'}
                                        onChange={(e) => updateEnv('CALL_HISTORY_RETENTION_DAYS', e.target.value)}
                                        tooltip="0 = unlimited (keep forever)"
                                    />
                                    <FormSelect
                                        label="Tool Diagnostic Redaction"
                                        value={(env['CALL_HISTORY_TOOL_REDACTION_MODE'] || 'strict').trim().toLowerCase()}
                                        onChange={(e) => updateEnv('CALL_HISTORY_TOOL_REDACTION_MODE', e.target.value)}
                                        options={[
                                            { value: 'strict', label: 'Strict — redact caller and routing data' },
                                            { value: 'show_routing', label: 'Show routing — keep destinations and extensions' },
                                            { value: 'off', label: 'Off — persist tool diagnostics verbatim' },
                                        ]}
                                        tooltip="Controls newly persisted in-call tool parameters, routing targets, and sensitive values echoed into tool messages. Existing records are unchanged."
                                    />
                                    <div className="col-span-full">
                                        <FormInput
                                            label="Database Path"
                                            value={env['CALL_HISTORY_DB_PATH'] || 'data/call_history.db'}
                                            onChange={(e) => updateEnv('CALL_HISTORY_DB_PATH', e.target.value)}
                                            placeholder="data/call_history.db"
                                        />
                                    </div>
                                </div>
                                {(env['CALL_HISTORY_TOOL_REDACTION_MODE'] || 'strict').trim().toLowerCase() === 'off' && (
                                    <div className="mt-4 flex gap-2 rounded-md border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-600 dark:text-red-400">
                                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                                        <span>Redaction is off. Future tool diagnostics may persist credentials and caller information in the database, API, exports, and backups.</span>
                                    </div>
                                )}
                                <p className="text-xs text-muted-foreground mt-3">
                                    Changes affect future tool executions after the AI Engine is recreated. Previously redacted values cannot be recovered.
                                </p>
                            </ConfigCard>
                            {token && <div id="env-database-export"><CallExportCard token={token} env={env} change={updateEnv} startOperation={startOperation}
                                savedUrl={hasEnvValue(savedEnv.AAVA_EXPORT_DB_URL)}
                                unsaved={Object.keys({ ...changes, ...secretChanges }).some(key => key.startsWith('AAVA_EXPORT_'))}
                                secretInput={renderSecretInput('Export database URL', 'AAVA_EXPORT_DB_URL', undefined, 'A PostgreSQL, MySQL or MariaDB connection URL.')} /></div>}
                        </ConfigSection>
                    </div>

                    {/* Outbound Campaign */}
                    <ConfigSection id="env-outbound" title="Outbound campaign (alpha)" description="Settings for outbound calling campaigns.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                <FormInput
                                    label="Extension Identity"
                                    value={env['AAVA_OUTBOUND_EXTENSION_IDENTITY'] || '6789'}
                                    onChange={(e) => updateEnv('AAVA_OUTBOUND_EXTENSION_IDENTITY', e.target.value)}
                                    tooltip="Extension used for FreePBX routing (sets AMPUSER + CALLERID)."
                                />
                                <FormInput
                                    label="AMD Context"
                                    value={env['AAVA_OUTBOUND_AMD_CONTEXT'] || 'aava-outbound-amd'}
                                    onChange={(e) => updateEnv('AAVA_OUTBOUND_AMD_CONTEXT', e.target.value)}
                                    tooltip="Dialplan context for AMD hop."
                                />
                                <FormSelect
                                    label="PBX Type"
                                    value={normalizeOutboundPbxType(
                                        env['AAVA_OUTBOUND_PBX_TYPE']
                                    )}
                                    onChange={(e) => updateEnv('AAVA_OUTBOUND_PBX_TYPE', e.target.value)}
                                    options={getOutboundPbxTypeOptions(
                                        env['AAVA_OUTBOUND_PBX_TYPE']
                                    )}
                                    tooltip="Controls PBX-specific channel variables for AAVA Campaigns. New VICIdial integrations use Call Scheduling → VICIdial Remote Agents; the legacy direct-origination value is shown only when already configured."
                                />
                                <FormInput
                                    label="Dial Context"
                                    value={env['AAVA_OUTBOUND_DIAL_CONTEXT'] || 'from-internal'}
                                    onChange={(e) => updateEnv('AAVA_OUTBOUND_DIAL_CONTEXT', e.target.value)}
                                    tooltip="Asterisk dialplan context for AAVA Campaign Local/ origination. FreePBX commonly uses from-internal."
                                />
                                <FormInput
                                    label="Dial Prefix"
                                    value={env['AAVA_OUTBOUND_DIAL_PREFIX'] || ''}
                                    onChange={(e) => updateEnv('AAVA_OUTBOUND_DIAL_PREFIX', e.target.value)}
                                    tooltip="Prefix prepended to the phone number for AAVA Campaign carrier routing."
                                />
                                <FormSelect
                                    label="Channel Tech"
                                    value={env['AAVA_OUTBOUND_CHANNEL_TECH'] || 'auto'}
                                    onChange={(e) => updateEnv('AAVA_OUTBOUND_CHANNEL_TECH', e.target.value)}
                                    options={[
                                        { value: 'auto', label: 'Auto (PJSIP \u2192 SIP)' },
                                        { value: 'pjsip', label: 'PJSIP only' },
                                        { value: 'sip', label: 'SIP only (chan_sip)' },
                                        { value: 'local_only', label: 'Local only (no probing)' },
                                    ]}
                                    tooltip="Channel technology used for AAVA Campaign internal extension probing."
                                />
                                <FormInput
                                    label="VICIdial API Username"
                                    value={env['VICIDIAL_API_USER'] || ''}
                                    onChange={(e) => updateEnv('VICIDIAL_API_USER', e.target.value)}
                                    tooltip="Dedicated least-privilege API user used by the VICIdial Remote Agent integration."
                                />
                                {renderSecretInput('VICIdial API Password', 'VICIDIAL_API_PASS', 'Dedicated API password')}
                                <FormInput
                                    label="Media Directory"
                                    value={env['AAVA_MEDIA_DIR'] || '/mnt/asterisk_media/ai-generated'}
                                    onChange={(e) => updateEnv('AAVA_MEDIA_DIR', e.target.value)}
                                    tooltip="Directory for voicemail drop and consent prompts."
                                />
                                <FormInput
                                    label="Upload Max Bytes"
                                    type="number"
                                    value={env['AAVA_VM_UPLOAD_MAX_BYTES'] || '12582912'}
                                    onChange={(e) => updateEnv('AAVA_VM_UPLOAD_MAX_BYTES', e.target.value)}
                                    tooltip="Maximum upload size for recordings (default 12MB)."
                                />
                            </div>
                            <p className="text-xs text-muted-foreground mt-3">
                                <strong>Note:</strong> Outbound calling is managed from Admin UI → Call Scheduling.
                            </p>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Container Permissions */}
                    <ConfigSection id="env-permissions" title="Container permissions" description="User/group IDs for container permission alignment.">
                        <ConfigCard>
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
                                <FormInput
                                    label="Asterisk UID"
                                    type="number"
                                    value={env['ASTERISK_UID'] || '995'}
                                    onChange={(e) => updateEnv('ASTERISK_UID', e.target.value)}
                                    tooltip="User ID of asterisk user on host (detect with: id -u asterisk)"
                                />
                                <FormInput
                                    label="Asterisk GID"
                                    type="number"
                                    value={env['ASTERISK_GID'] || '995'}
                                    onChange={(e) => updateEnv('ASTERISK_GID', e.target.value)}
                                    tooltip="Group ID of asterisk group on host (detect with: id -g asterisk)"
                                />
                                <FormInput
                                    label="Docker GID"
                                    type="number"
                                    value={env['DOCKER_GID'] || '999'}
                                    onChange={(e) => updateEnv('DOCKER_GID', e.target.value)}
                                    tooltip="Docker socket group ID (detect with: stat -c '%g' /var/run/docker.sock)"
                                />
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Docker Build Settings */}
                    <ConfigSection id="env-docker-build" title="Docker build settings" description="Control which ML backends are included in the Local AI Server image.">
                        <ConfigCard>
                            <div className="rounded-md bg-amber-500/10 border border-amber-500/20 p-3 mb-4">
                                <div className="flex items-start gap-2">
                                    <AlertTriangle className="w-5 h-5 text-amber-500 mt-0.5 flex-shrink-0" />
                                    <div className="text-sm">
                                        <p className="font-medium text-amber-600 dark:text-amber-400">Build-time settings — require rebuild</p>
                                        <p className="text-muted-foreground mt-1">
                                            These settings control which packages are installed during <code className="px-1 py-0.5 bg-muted rounded text-xs">docker compose build</code>. 
                                            After changing, run: <code className="px-1 py-0.5 bg-muted rounded text-xs">docker compose build --no-cache local_ai_server</code>
                                        </p>
                                    </div>
                                </div>
                            </div>
                            <div className="space-y-4">
                                <h4 className="text-sm font-medium text-muted-foreground">STT Backends</h4>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <FormSwitch
                                        id="include-vosk"
                                        label="Vosk"
                                        description="Lightweight offline STT (default, ~50MB)"
                                        checked={isTrue(env['INCLUDE_VOSK'] || 'true')}
                                        onChange={(e) => updateEnv('INCLUDE_VOSK', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-sherpa"
                                        label="Sherpa-ONNX"
                                        description="Fast streaming STT with ONNX runtime"
                                        checked={isTrue(env['INCLUDE_SHERPA'] || 'true')}
                                        onChange={(e) => updateEnv('INCLUDE_SHERPA', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-faster-whisper"
                                        label="Faster Whisper"
                                        description="High-accuracy Whisper (larger, GPU recommended)"
                                        checked={isTrue(env['INCLUDE_FASTER_WHISPER'])}
                                        onChange={(e) => updateEnv('INCLUDE_FASTER_WHISPER', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-whisper-cpp"
                                        label="Whisper.cpp"
                                        description="Whisper.cpp STT (requires local ggml .bin model file)"
                                        checked={isTrue(env['INCLUDE_WHISPER_CPP'])}
                                        onChange={(e) => updateEnv('INCLUDE_WHISPER_CPP', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-tone"
                                        label="T-one"
                                        description="Russian telephony STT with ONNX + pyctcdecode + KenLM"
                                        checked={isTrue(env['INCLUDE_TONE'])}
                                        onChange={(e) => updateEnv('INCLUDE_TONE', e.target.checked ? 'true' : 'false')}
                                    />
                                </div>
                                
                                <h4 className="text-sm font-medium text-muted-foreground pt-4">TTS Backends</h4>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <FormSwitch
                                        id="include-piper"
                                        label="Piper"
                                        description="Fast local TTS (default, ~20MB)"
                                        checked={isTrue(env['INCLUDE_PIPER'] || 'true')}
                                        onChange={(e) => updateEnv('INCLUDE_PIPER', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-kokoro"
                                        label="Kokoro"
                                        description="Premium quality voices (~200MB)"
                                        checked={isTrue(env['INCLUDE_KOKORO'] || 'true')}
                                        onChange={(e) => updateEnv('INCLUDE_KOKORO', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-melotts"
                                        label="MeloTTS"
                                        description="CPU-optimized multilingual TTS (~500MB)"
                                        checked={isTrue(env['INCLUDE_MELOTTS'])}
                                        onChange={(e) => updateEnv('INCLUDE_MELOTTS', e.target.checked ? 'true' : 'false')}
                                    />
                                </div>
                                
                                <h4 className="text-sm font-medium text-muted-foreground pt-4">LLM & Other</h4>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <FormSwitch
                                        id="include-llama"
                                        label="llama.cpp"
                                        description="Local LLM inference (default)"
                                        checked={isTrue(env['INCLUDE_LLAMA'] || 'true')}
                                        onChange={(e) => updateEnv('INCLUDE_LLAMA', e.target.checked ? 'true' : 'false')}
                                    />
                                    <FormSwitch
                                        id="include-kroko"
                                        label="Kroko Embedded"
                                        description="Embedded Kroko ONNX server binary"
                                        checked={isTrue(env['INCLUDE_KROKO_EMBEDDED'])}
                                        onChange={(e) => updateEnv('INCLUDE_KROKO_EMBEDDED', e.target.checked ? 'true' : 'false')}
                                    />
                                </div>
                                {isTrue(env['INCLUDE_KROKO_EMBEDDED']) && (
                                    <div className="pt-2">
                                        <FormInput
                                            label="Kroko Server SHA256"
                                            value={env['KROKO_SERVER_SHA256'] || ''}
                                            onChange={(e) => updateEnv('KROKO_SERVER_SHA256', e.target.value)}
                                            tooltip="Required when INCLUDE_KROKO_EMBEDDED=true. Pins the vendor kroko-server binary checksum used at build time."
                                        />
                                    </div>
                                )}
                            </div>
                        </ConfigCard>
                    </ConfigSection>

                    {/* Other Variables */}
                    {otherSettings.length > 0 && (
                        <ConfigSection id="env-other" title="Other variables" description="Additional environment variables found in .env file.">
                            <ConfigCard>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    {otherSettings.map(key => isSecretMarker(savedEnv[key]) ? renderSecretInput(key, key) : (
                                        <FormInput
                                            key={key}
                                            label={key}
                                            value={env[key] || ''}
                                            onChange={(e) => updateEnv(key, e.target.value)}
                                        />
                                    ))}
                                </div>
                            </ConfigCard>
                        </ConfigSection>
                    )}
                </>
            )}
        </fieldset>
    );
};

export default EnvPage;
