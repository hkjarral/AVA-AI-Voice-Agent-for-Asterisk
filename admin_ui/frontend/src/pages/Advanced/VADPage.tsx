import { showServiceRecovery, serviceRefusalMessage } from '../../utils/serviceRecovery';
import {Link} from 'react-router-dom';
import { Field, Select } from '@/components/ui';
import { useState, useEffect } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import {PageHeader} from '../../components/ui/PageHeader';
import {SaveBar} from '../../components/ui/SaveBar';
import {useYamlSettings} from '../../hooks/useYamlSettings';
import { AlertCircle, RefreshCw, Loader2 } from 'lucide-react';
import { YamlErrorBanner } from '../../components/ui/YamlErrorBanner';
import { ConfigSection } from '../../components/ui/ConfigSection';
import { SectionChips } from '../../components/shell/SectionChips';
import { BargeInFields } from './BargeInFields';
import { VADResolvedTable, type VADResolvedStatus } from './VADResolved';
import { FormInput, FormSwitch } from '../../components/ui/FormComponents';
import { useRestartRequired } from '../../hooks/useRestartRequired';

const VAD_UTTERANCE_EXPERT_STORAGE_KEY = 'aava.ui.vad.utteranceExpert';

// One set of labels for the select and the header line.
const VAD_MODE_LABELS: Record<string, string> = { auto: 'Auto (per-provider)', local: 'Always local VAD', provider: 'Always provider VAD' };

const VADPage = () => {
    const [resolved, setResolved] = useState<VADResolvedStatus | null>(null);
    const refreshResolved = async () => {
        try { const response = await axios.get<VADResolvedStatus>('/api/config/vad/resolved'); setResolved(response.data); }
        catch { setResolved(null); }
    };
    useEffect(() => { void refreshResolved(); }, []);
    const { confirm } = useConfirmDialog();
    const { restartRequired, refetch } = useRestartRequired();
    const [restartingEngine, setRestartingEngine] = useState(false);
    const [applyMethod, setApplyMethod] = useState<string>('restart');
    const [showUtteranceExpert, setShowUtteranceExpert] = useState<boolean>(() => {
        try {
            const v = localStorage.getItem(VAD_UTTERANCE_EXPERT_STORAGE_KEY);
            if (v === 'true') return true;
            if (v === 'false') return false;
        } catch {
            // Ignore storage failures.
        }
        return false;
    });

    useEffect(() => {
        try {
            localStorage.setItem(VAD_UTTERANCE_EXPERT_STORAGE_KEY, showUtteranceExpert ? 'true' : 'false');
        } catch {
            // Ignore.
        }
    }, [showUtteranceExpert]);


    const {form, config, yamlError, setConfig} = useYamlSettings(response => {
        setApplyMethod(response.recommended_apply_method || 'restart');
        void refetch();
        void refreshResolved();
    });

    const handleApplyAIEngine = async (force: boolean = false) => {
        setRestartingEngine(true);
        try {
            // Prefer hot-reload (no dropped calls) when the backend says it suffices (MED-R1).
            if (applyMethod === 'hot_reload') {
                const response = await axios.post('/api/system/containers/ai_engine/reload');

                if (response.data?.restart_required) {
                    setApplyMethod('restart');
                    await refetch();
                    toast.warning('Hot reload applied partially', { description: response.data.message || 'Restart AI Engine to fully apply changes' });
                    return;
                }

                if (response.data?.status === 'success') {
                    await refetch();
                    toast.success('AI Engine hot reloaded! Changes are now active.');
                    return;
                }

                toast.info(`Hot reload response: ${response.data?.message || 'unknown status'}`);
                return;
            }

            const response = await axios.post(`/api/system/containers/ai_engine/restart?force=${force}`);

            if (showServiceRecovery(response.data)) return;
            if (response.data.status === 'warning') {
                const confirmForce = await confirm({
                    title: 'Force Restart?',
                    description: `${response.data.message}\n\nDo you want to force restart anyway? This may disconnect active calls.`,
                    confirmText: 'Force Restart',
                    variant: 'destructive'
                });
                if (confirmForce) {
                    setRestartingEngine(false);
                    return handleApplyAIEngine(true);
                }
                return;
            }

            if (response.data.status === 'degraded') {
                toast.warning('AI Engine restarted but may not be fully healthy', { description: response.data.output || 'Please verify manually' });
                return;
            }

            if (response.data.status === 'success') {
                await refetch();
                toast.success('AI Engine restarted! Changes are now active.');
            }
        } catch (error: unknown) {
            const failure = error as { response?: { data?: { detail?: unknown } }; message?: string };
            const actionLabel = applyMethod === 'hot_reload' ? 'hot reload' : 'restart';
            toast.error(`Failed to ${actionLabel} AI Engine`, { description: serviceRefusalMessage(failure.response?.data?.detail, failure.message || 'Request failed') });
        } finally {
            setRestartingEngine(false);
        }
    };

    const updateVADConfig = (field: string, value: string | number | boolean) => {
        setConfig({
            ...config,
            vad: {
                ...config.vad,
                [field]: value
            }
        });
    };

    useEffect(() => {
        const vad = config?.vad || {};
        const hasExpertOverrides = [
            'min_utterance_duration_ms',
            'max_utterance_duration_ms',
            'utterance_padding_ms',
            'fallback_buffer_size',
        ].some((field) => vad[field] !== undefined);
        if (hasExpertOverrides) {
            setShowUtteranceExpert(true);
        }
    }, [config?.vad]);

    if (form.loading) return <div className="p-8 text-center text-muted-foreground">Loading configuration...</div>;

    if (!form.value && form.error != null) return <div role="alert">Could not load configuration. <button onClick={form.reload}>Retry</button></div>;
    if (yamlError) return (
        <div className="space-y-6">
            <YamlErrorBanner error={yamlError} />
        </div>
    );

    const vadConfig = config.vad || {};
    const noInputConfig = config.no_input || {};
    const configuredMode = vadConfig.vad_mode ?? 'auto';
    const effectiveVadMode = configuredMode === 'auto' && vadConfig.use_provider_vad ? 'provider' : configuredMode;
    const selectVadMode = (mode: string) => {
        const vad = { ...vadConfig };
        delete vad.use_provider_vad;
        setConfig({ ...config, vad: { ...vad, vad_mode: mode } });
    };

    const bannerMessage = applyMethod === 'hot_reload'
        ? 'Changes saved. Apply Changes to hot reload AI Engine without dropping active calls.'
        : 'Changes to VAD configurations require an AI Engine restart to take effect.';

    return (
        <div className="space-y-6">
            {restartRequired && (
                <div className="bg-orange-500/15 border-orange-500/30 border text-yellow-800 dark:text-yellow-500 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center">
                        <AlertCircle className="w-5 h-5 mr-2" />
                        {bannerMessage}
                    </div>
                    <button
                        onClick={() => handleApplyAIEngine(false)}
                        disabled={restartingEngine}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-orange-500 text-white hover:bg-orange-600 font-medium disabled:opacity-50"
                    >
                        {restartingEngine ? (
                            <Loader2 className="w-3 h-3 mr-1.5 animate-spin" />
                        ) : (
                            <RefreshCw className="w-3 h-3 mr-1.5" />
                        )}
                        {restartingEngine
                            ? (applyMethod === 'hot_reload' ? 'Applying...' : 'Restarting...')
                            : (applyMethod === 'hot_reload' ? 'Apply Changes' : 'Restart AI Engine')}
                    </button>
                </div>
            )}

            <PageHeader title="Voice activity detection" readiness={{ label: `Enhanced VAD ${vadConfig.enhanced_enabled ? 'on' : 'off'}`, facts: [
                `Mode: ${VAD_MODE_LABELS[effectiveVadMode] ?? effectiveVadMode}`,
                `Inactivity watchdog ${(noInputConfig.enabled ?? true) ? 'on' : 'off'} · ${noInputConfig.initial_timeout_sec ?? 30} s / ${noInputConfig.grace_timeout_sec ?? 15} s · Inbound ${(noInputConfig.inbound_enabled ?? true) ? 'on' : 'off'} / Outbound ${noInputConfig.outbound_enabled ? 'on' : 'off'}`,
                `Barge-in ${(config.barge_in?.enabled ?? true) ? 'on' : 'off'}`,
            ] }} actions={
                <><span className="text-xs text-muted-foreground">Applies to new calls</span><SaveBar dirty={form.dirty} saving={form.saving} error={form.error} lastResult={form.lastResult}
                    onSave={form.save} onReset={form.reset}/></>
            }/>

            <SectionChips sections={[
                {id:'primary-detection',label:'Primary detection'}, {id:'barge-in',label:'Barge-in'},
                {id:'caller-inactivity',label:'Caller inactivity'}, {id:'engine-vad',label:'Engine VAD'},
                {id:'utterance-controls',label:'Utterance controls'}, {id:'upstream-squelch',label:'Upstream squelch'},
            ]}/>
            <div id="primary-detection"/>
            <ConfigSection title="Primary detection" description="Main VAD settings for speech detection.">
                <div>
                    <div className="space-y-6">
                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormSwitch
                                label="Enhanced VAD"
                                description="Use advanced algorithms for better accuracy."
                                tooltip="Enables engine-side VAD (energy + optional WebRTC VAD) used for local heuristics like barge-in fallback and silence robustness. Does not change provider-owned turn-taking."
                                checked={vadConfig.enhanced_enabled ?? false}
                                onChange={(e) => updateVADConfig('enhanced_enabled', e.target.checked)}
                            />
                            <div className="space-y-2">
                                <Field label="VAD Mode" help="Choose automatic per-provider detection, always local VAD, or always provider VAD.">
                                    <Select
                                        className="flex h-9 bg-transparent py-1 shadow-sm transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                                        value={effectiveVadMode}
                                        onChange={(e) => selectVadMode(e.target.value)}
                                    >
                                        {Object.entries(VAD_MODE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                                    </Select>
                                </Field>
                                <p className="text-xs text-muted-foreground">
                                    {effectiveVadMode === 'local'
                                        ? 'Local Enhanced + WebRTC VAD active for all providers.'
                                        : effectiveVadMode === 'provider'
                                        ? 'Provider-managed turn detection for all providers (legacy behavior).'
                                        : 'Automatically decides per-provider: providers with native VAD + barge-in (e.g. OpenAI Realtime) use provider VAD; others (e.g. Google Live) use local VAD.'}
                                </p>
                            </div>
                        </div>

                        <VADResolvedTable status={resolved}/>

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="Energy Threshold (RMS)"
                                type="number"
                                value={vadConfig.energy_threshold ?? 1500}
                                onChange={(e) => updateVADConfig('energy_threshold', parseInt(e.target.value))}
                                tooltip="Engine VAD energy threshold (RMS over PCM16). Higher = less sensitive (fewer false triggers), lower = more sensitive (better for quiet callers). Only applies when Enhanced VAD is enabled."
                                disabled={!vadConfig.enhanced_enabled}
                            />
                            <FormInput
                                label="Confidence Threshold"
                                type="number"
                                step="0.05"
                                min="0"
                                max="1"
                                value={vadConfig.confidence_threshold ?? 0.6}
                                onChange={(e) => updateVADConfig('confidence_threshold', parseFloat(e.target.value))}
                                tooltip="Confidence required for engine VAD decisions (0.0–1.0). Used by engine heuristics; providers may implement their own confidence/endpointing. Only applies when Enhanced VAD is enabled."
                                disabled={!vadConfig.enhanced_enabled}
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormSwitch
                                label="Adaptive Threshold"
                                description="Adapt energy threshold based on observed noise floor."
                                tooltip="When enabled, engine VAD raises the effective energy threshold in noisy environments so background noise doesn’t trigger speech."
                                checked={vadConfig.adaptive_threshold_enabled ?? true}
                                onChange={(e) => updateVADConfig('adaptive_threshold_enabled', e.target.checked)}
                            />
                            <FormInput
                                label="Noise Adaptation Rate"
                                type="number"
                                step="0.05"
                                min="0"
                                max="1"
                                value={vadConfig.noise_adaptation_rate ?? 0.1}
                                onChange={(e) => updateVADConfig('noise_adaptation_rate', parseFloat(e.target.value))}
                                tooltip="How quickly the adaptive threshold reacts to background noise (0.0–1.0). Higher reacts faster but can over-adjust on short noise bursts."
                            />
                        </div>
                    </div>
                </div>
            </ConfigSection>

            <div id="barge-in" className="space-y-6">
                <BargeInFields config={config} updateBargeInConfig={(field,value)=>setConfig({...config,barge_in:{...config.barge_in,[field]:value}})}/>
                <VADResolvedTable status={resolved} bargeIn/>
            </div>
            <div id="caller-inactivity"/>
            <ConfigSection title="Caller inactivity" description="Agents inherit these defaults unless they have their own inactivity settings.">
                <div>
                    <dl className="grid gap-3 text-sm sm:grid-cols-2 xl:grid-cols-3">
                        {Object.entries({
                            'Inactivity watchdog': (noInputConfig.enabled ?? true) ? 'Enabled' : 'Disabled',
                            'Inbound calls': (noInputConfig.inbound_enabled ?? true) ? 'Enabled' : 'Disabled',
                            'Outbound calls': noInputConfig.outbound_enabled ? 'Enabled' : 'Disabled',
                            'Initial silence': (noInputConfig.initial_timeout_sec ?? 30)+' seconds',
                            'Reply grace period': (noInputConfig.grace_timeout_sec ?? 15)+' seconds',
                            'Check-in attempts': noInputConfig.max_check_ins ?? 1,
                            'Check-in message': noInputConfig.check_in_message ?? 'Are you still there?',
                            'Final message': noInputConfig.final_message ?? "I still can't hear you, so I'll end the call now. Goodbye.",
                        }).map(([name,value])=><div key={name}><dt className="text-muted-foreground">{name}</dt><dd>{value}</dd></div>)}
                    </dl>
                    <p className="mt-3 text-sm">These are the defaults. {resolved?.inactivity_overrides ? `${resolved.inactivity_overrides.count} of ${resolved.inactivity_overrides.total_agents} agents override them (${resolved.inactivity_overrides.agents.join(', ') || 'none'}).` : 'Agent overrides unavailable.'}</p>
                    <Link className="mt-3 inline-block text-brand-text underline" to="/agents">Manage caller inactivity on Agents</Link>
                </div>
            </ConfigSection>

            <div id="engine-vad"/>
            <ConfigSection title="Engine VAD (WebRTC)" description="Engine-side fallback heuristics (barge-in + safety), using WebRTC VAD when available.">
                <div>
                    <div className="space-y-6">
                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormSwitch
                                label="Enable Engine Fallback"
                                description="Allow periodic forwarding / heuristics during extended silence (engine-side)."
                                tooltip="If the engine believes the caller is silent for too long, it periodically lets audio through to avoid getting “stuck” on mis-detected silence. Does not affect providers that continuously stream audio."
                                checked={vadConfig.fallback_enabled ?? true}
                                onChange={(e) => updateVADConfig('fallback_enabled', e.target.checked)}
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="Fallback Interval (ms)"
                                type="number"
                                value={vadConfig.fallback_interval_ms ?? 1500}
                                onChange={(e) => updateVADConfig('fallback_interval_ms', parseInt(e.target.value))}
                                tooltip="After this much detected silence, engine may periodically allow audio through for robustness (default: 1500ms). Increase to reduce background noise leakage; decrease if calls feel “stuck”."
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
                            <FormInput
                                label="Aggressiveness (0-3)"
                                type="number"
                                min="0"
                                max="3"
                                value={vadConfig.webrtc_aggressiveness ?? 1}
                                onChange={(e) => updateVADConfig('webrtc_aggressiveness', parseInt(e.target.value))}
                                tooltip="WebRTC VAD aggressiveness (0–3). Higher = more aggressive silence detection (fewer false speech triggers) but may miss quiet speech."
                            />
                            <FormInput
                                label="Start Frames"
                                type="number"
                                value={vadConfig.webrtc_start_frames ?? 2}
                                onChange={(e) => updateVADConfig('webrtc_start_frames', parseInt(e.target.value))}
                                tooltip="Number of consecutive “speech” frames needed to declare speech started. Higher reduces false starts but increases detection latency."
                            />
                            <FormInput
                                label="End Silence Frames"
                                type="number"
                                value={vadConfig.webrtc_end_silence_frames ?? 15}
                                onChange={(e) => updateVADConfig('webrtc_end_silence_frames', parseInt(e.target.value))}
                                tooltip="Number of consecutive “silence” frames needed to declare speech ended. Higher avoids cutting off trailing words but increases tail latency."
                            />
                        </div>
                    </div>
                </div>
            </ConfigSection>

            <div id="utterance-controls"/>
            <ConfigSection
                title="Utterance controls"
                description="Fine-grained utterance boundary tuning for engine-side heuristics."
            >
                <div>
                    <div className="space-y-6">
                        <div className="border border-amber-300/40 rounded-lg p-3 bg-amber-500/5">
                            <FormSwitch
                                label="Utterance Expert Settings"
                                description="Enable editing of low-level utterance timing and buffer controls."
                                checked={showUtteranceExpert}
                                onChange={(e) => setShowUtteranceExpert(e.target.checked)}
                                className="mb-0 border-0 p-0 bg-transparent"
                            tooltip="Enable editing of low-level utterance timing and buffering; existing values stay read-only until enabled."
                        />
                            <p className={`text-xs mt-2 ${showUtteranceExpert ? 'text-amber-700 dark:text-amber-400' : 'text-muted-foreground'}`}>
                                {showUtteranceExpert
                                    ? 'Warning: these controls can clip speech, delay turn-taking, or over-buffer audio if tuned aggressively.'
                                    : 'Expert values are visible and read-only until enabled.'}
                            </p>
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="Min Utterance Duration (ms)"
                                type="number"
                                value={vadConfig.min_utterance_duration_ms ?? 800}
                                onChange={(e) => updateVADConfig('min_utterance_duration_ms', parseInt(e.target.value))}
                                tooltip="Minimum duration to consider detected speech a valid utterance."
                                disabled={!showUtteranceExpert}
                            />
                            <FormInput
                                label="Max Utterance Duration (ms)"
                                type="number"
                                value={vadConfig.max_utterance_duration_ms ?? 8000}
                                onChange={(e) => updateVADConfig('max_utterance_duration_ms', parseInt(e.target.value))}
                                tooltip="Hard cap for a single utterance before forced boundary handling."
                                disabled={!showUtteranceExpert}
                            />
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="Utterance Padding (ms)"
                                type="number"
                                value={vadConfig.utterance_padding_ms ?? 100}
                                onChange={(e) => updateVADConfig('utterance_padding_ms', parseInt(e.target.value))}
                                tooltip="Extra audio kept around utterance boundaries for naturalness."
                                disabled={!showUtteranceExpert}
                            />
                            <FormInput
                                label="Fallback Buffer Size (bytes)"
                                type="number"
                                value={vadConfig.fallback_buffer_size ?? 128000}
                                onChange={(e) => updateVADConfig('fallback_buffer_size', parseInt(e.target.value))}
                                tooltip="Internal fallback buffer size used by engine-side VAD fallback paths."
                                disabled={!showUtteranceExpert}
                            />
                        </div>
                    </div>
                </div>
            </ConfigSection>

            <div id="upstream-squelch"/>
            {(resolved?.transport || config.audio_transport) === 'audiosocket' ? <ConfigSection
                title="Upstream squelch"
                description="AudioSocket only: optional noise squelch for continuous-audio providers with server-side VAD. Save and restart AI Engine to apply settings."
            >
                <div>
                    <div className="space-y-6">
                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormSwitch
                                label="Enable Upstream Squelch"
                                description="Replace non-speech frames with silence for server-VAD providers."
                                tooltip="On AudioSocket, replace frames below the adaptive energy threshold with silence. Independent speech evidence protects speech from noise-floor learning and lets sustained non-speech noise raise the floor, even if it briefly opens the squelch. RTP, Media WebSocket, Local full agent and modular pipelines bypass this squelch. Speech-like noise may still pass, and aggressive thresholds can suppress quiet callers."
                                checked={vadConfig.upstream_squelch_enabled ?? true}
                                onChange={(e) => updateVADConfig('upstream_squelch_enabled', e.target.checked)}
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="Base RMS Threshold"
                                type="number"
                                min="0"
                                value={vadConfig.upstream_squelch_base_rms ?? 200}
                                onChange={(e) => updateVADConfig('upstream_squelch_base_rms', parseInt(e.target.value))}
                                tooltip="Minimum RMS threshold in PCM16 space, also used as the initial threshold before a noise floor is established. Higher blocks more low-energy audio but may suppress quiet callers."
                            />
                            <FormInput
                                label="Noise Factor"
                                type="number"
                                step="0.1"
                                min="0"
                                value={vadConfig.upstream_squelch_noise_factor ?? 2.5}
                                onChange={(e) => updateVADConfig('upstream_squelch_noise_factor', parseFloat(e.target.value))}
                                tooltip="Dynamic threshold multiplier: threshold = max(base_rms, noise_floor_rms × noise_factor). Increase to be more conservative about what counts as speech."
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="Noise EMA Alpha"
                                type="number"
                                step="0.01"
                                min="0"
                                max="1"
                                value={vadConfig.upstream_squelch_noise_ema_alpha ?? 0.06}
                                onChange={(e) => updateVADConfig('upstream_squelch_noise_ema_alpha', parseFloat(e.target.value))}
                                tooltip="Noise floor smoothing factor (0–1). Independently detected non-speech can update the floor even while the squelch is open; detected speech does not train it. Higher adapts faster. Zero disables noise-floor adaptation."
                            />
                            <FormInput
                                label="Min Speech Frames"
                                type="number"
                                min="1"
                                value={vadConfig.upstream_squelch_min_speech_frames ?? 2}
                                onChange={(e) => updateVADConfig('upstream_squelch_min_speech_frames', parseInt(e.target.value))}
                                tooltip="Hysteresis: number of consecutive speech frames required before the engine considers the caller “speaking”. Higher reduces false positives but can increase detection latency."
                            />
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <FormInput
                                label="End Silence Frames"
                                type="number"
                                min="1"
                                value={vadConfig.upstream_squelch_end_silence_frames ?? 15}
                                onChange={(e) => updateVADConfig('upstream_squelch_end_silence_frames', parseInt(e.target.value))}
                                tooltip="Hysteresis: number of consecutive silence frames required to exit speaking state. Higher avoids toggling during noise, but may keep speech ‘open’ longer."
                            />
                        </div>
                    </div>
                </div>
            </ConfigSection> : <section aria-labelledby="upstream-squelch-title" className="rounded-xl border border-dashed border-border p-4 text-sm">
                <h3 id="upstream-squelch-title" className="font-semibold">Upstream squelch</h3>
                <p className="mt-1 text-muted-foreground">Not in use: the audio transport is {resolved?.transport || config.audio_transport || 'unknown'}. This section appears with its settings when the transport is AudioSocket (Audio transport → Transport method).</p>
            </section>}
        </div>
    );
};

export default VADPage;
