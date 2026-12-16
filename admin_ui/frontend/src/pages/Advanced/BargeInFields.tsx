import {useEffect, useState} from 'react';
import { ConfigSection } from '../../components/ui/ConfigSection';
import { FormInput, FormSwitch } from '../../components/ui/FormComponents';
import type { useYamlSettings } from '../../hooks/useYamlSettings';

export function BargeInFields({config, updateBargeInConfig}: {config: ReturnType<typeof useYamlSettings>['config']; updateBargeInConfig: (field: string, value: unknown) => void}) {
    const bargeInConfig = config.barge_in || {};
    const providerFallbackProviders = Array.isArray(bargeInConfig.provider_fallback_providers)
        ? (bargeInConfig.provider_fallback_providers as string[]).filter(Boolean)
        : [];
    const providerFallbackProvidersStr = providerFallbackProviders.join(', ');
    const providerFallbackMinByProvider =
        bargeInConfig.provider_fallback_min_ms_by_provider &&
        typeof bargeInConfig.provider_fallback_min_ms_by_provider === 'object' &&
        !Array.isArray(bargeInConfig.provider_fallback_min_ms_by_provider)
            ? bargeInConfig.provider_fallback_min_ms_by_provider
            : {};

    const preGreeting = bargeInConfig.pre_greeting_input_suppress_ms;
    const error = preGreeting !== undefined && (typeof preGreeting !== 'number' || !Number.isInteger(preGreeting) || preGreeting < 0 || preGreeting > 10000)
        ? 'Enter a whole number from 0 to 10000 ms.' : undefined;
    const [advancedOpen, setAdvancedOpen] = useState(false);
    useEffect(() => {if (error) setAdvancedOpen(true);}, [error]);
    return <>
            <ConfigSection
                title="Barge-in"
                description="Allow callers to interrupt the AI while it's speaking."
            >
                <div>
                    <div className="space-y-6">
                        <FormSwitch
                            label="Enable Barge-in"
                            description="Allow users to interrupt the AI agent during TTS playback."
                            tooltip="When enabled, the engine immediately flushes/stops local agent audio when it detects caller speech during an agent response."
                            checked={bargeInConfig.enabled ?? true}
                            onChange={(e) => updateBargeInConfig('enabled', e.target.checked)}
                        />

                        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                            <div><FormInput aria-describedby="barge-energy-hint"
                                label="Energy Threshold"
                                type="number"
                                value={bargeInConfig.energy_threshold ?? 1000}
                                onChange={(e) => updateBargeInConfig('energy_threshold', parseInt(e.target.value))}
                                tooltip="Caller energy threshold (RMS over PCM16) for provider-owned mode. Higher = less sensitive (fewer false barge-ins), lower = more sensitive (better for quiet callers). For pipelines, see 'Pipeline Energy Threshold' in Advanced settings below."
                            /><p id="barge-energy-hint" className="mt-1 text-xs text-muted-foreground">Increase if barge-in is too sensitive (500-1200 typical)</p></div>
                            <FormInput
                                label="Minimum Duration (ms)"
                                type="number"
                                value={bargeInConfig.min_ms ?? 250}
                                onChange={(e) => updateBargeInConfig('min_ms', parseInt(e.target.value))}
                                tooltip="Minimum sustained caller speech time required before triggering barge-in. Higher reduces false triggers but feels less responsive."
                            />
                            <FormInput
                                label="Cooldown (ms)"
                                type="number"
                                value={bargeInConfig.cooldown_ms ?? 500}
                                onChange={(e) => updateBargeInConfig('cooldown_ms', parseInt(e.target.value))}
                                tooltip="Minimum time between barge-in triggers. Prevents repeated triggers from echo/noise after an interruption."
                            />
                            <div><FormInput aria-describedby="barge-protection-hint"
                                label="Post-TTS Protection (ms)"
                                type="number"
                                value={bargeInConfig.post_tts_end_protection_ms ?? 250}
                                onChange={(e) => updateBargeInConfig('post_tts_end_protection_ms', parseInt(e.target.value))}
                                tooltip="Suppress caller input briefly after agent playback to reject echo tails. Zero disables the guard. Longer values can clip an early reply. Google with engine-managed gating sends silence and counts the quiet time after playback. Gemini 3.8 and 4 in full-duplex mode keep receiving caller audio and use Google to confirm interruptions. Other continuous-input providers also keep receiving audio."
                            /><p id="barge-protection-hint" className="mt-1 text-xs text-muted-foreground">Increase if you see immediate re-triggers after TTS ends (200-600ms typical)</p></div>
                            <div><FormInput aria-describedby="barge-suppress-hint"
                                label="Provider Output Suppress (ms)"
                                type="number"
                                value={bargeInConfig.provider_output_suppress_ms ?? 1200}
                                onChange={(e) => updateBargeInConfig('provider_output_suppress_ms', parseInt(e.target.value))}
                                tooltip="After a barge-in, locally suppress provider audio briefly so previously generated speech doesn’t “resume” mid-sentence."
                            /><p id="barge-suppress-hint" className="mt-1 text-xs text-muted-foreground">Increase if provider resumes speaking pre-barge audio (800-1600ms typical)</p></div>
                        </div>

                    </div>
                </div>
            </ConfigSection>

            <ConfigSection
                title="Advanced"
                description="Additional knobs for provider-owned vs pipeline modes."
            >
                <div>
                    <details className="space-y-4" open={advancedOpen} onToggle={event => setAdvancedOpen(event.currentTarget.open)}>
                        <summary className="cursor-pointer text-sm font-medium">Show advanced settings</summary>
                        <div className="space-y-8 pt-4">
                            <div className="space-y-4">
                                <div className="text-sm font-medium">Protection windows</div>
                                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                    <div><FormInput label="Pre-Greeting Input Suppress (ms)" type="number" min={0} max={10000} step={1} aria-invalid={Boolean(error)}
                                        value={preGreeting === undefined ? 8000 : typeof preGreeting === 'number' ? preGreeting : String(preGreeting ?? '')}
                                        onChange={event => {const raw = event.target.value; updateBargeInConfig('pre_greeting_input_suppress_ms', /^\d+$/.test(raw) ? Number(raw) : raw);}}
                                        tooltip="Suppress caller input before the greeting starts. Zero disables the guard. Does not delay the greeting." />
                                        {error && <p role="alert">{error}</p>}</div>
                                    <FormInput
                                        label="Initial Protection (ms)"
                                        type="number"
                                        value={bargeInConfig.initial_protection_ms ?? 200}
                                        onChange={(e) => updateBargeInConfig('initial_protection_ms', parseInt(e.target.value))}
                                        tooltip="Short guard window at the start of agent output to avoid triggering on initial burst/codec artifacts."
                                    />
                                    <FormInput
                                        label="Greeting Protection (ms)"
                                        type="number"
                                        value={bargeInConfig.greeting_protection_ms ?? 0}
                                        onChange={(e) => updateBargeInConfig('greeting_protection_ms', parseInt(e.target.value))}
                                        tooltip="Extra guard window during the initial greeting turn (useful if greetings are short and prone to false triggers)."
                                    />
                                </div>
                            </div>

                            <div className="space-y-4">
                                <div className="text-sm font-medium">Provider-owned mode</div>
                                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                    <FormSwitch
                                        label="Provider Fallback Enabled"
                                        description="Use local VAD fallback only for providers that don’t emit explicit interruption events."
                                        tooltip="If enabled, the engine can trigger barge-in using local VAD only after media is confirmed and only for the providers listed below."
                                        checked={bargeInConfig.provider_fallback_enabled ?? true}
                                        onChange={(e) => updateBargeInConfig('provider_fallback_enabled', e.target.checked)}
                                    />
                                    <FormInput
                                        label="Provider Fallback Providers"
                                        type="text"
                                        value={providerFallbackProvidersStr}
                                        onChange={(e) =>
                                            updateBargeInConfig(
                                                'provider_fallback_providers',
                                                (e.target.value || '')
                                                    .split(',')
                                                    .map((s) => s.trim())
                                                    .filter(Boolean)
                                            )
                                        }
                                        tooltip="Comma-separated provider names where local fallback may apply (e.g., google_live, deepgram)."
                                    />
                                    <FormInput
                                        label="Grok Fallback Min Duration (ms)"
                                        type="number"
                                        value={providerFallbackMinByProvider.grok ?? 120}
                                        onChange={(e) => {
                                            const value = Number.parseInt(e.target.value, 10);
                                            if (!Number.isFinite(value)) return;
                                            const boundedValue = Math.min(5000, Math.max(40, value));
                                            updateBargeInConfig(
                                                'provider_fallback_min_ms_by_provider',
                                                {
                                                    ...providerFallbackMinByProvider,
                                                    grok: boundedValue,
                                                }
                                            );
                                        }}
                                        min={40}
                                        max={5000}
                                        tooltip="Grok-only local fallback threshold for short commands such as ‘stop’. Other hosted providers continue to use Minimum Duration above. Isolation, VAD, energy, cooldown, and protection guards still apply."
                                    />
                                    <FormInput
                                        label="Suppress Extend (ms)"
                                        type="number"
                                        value={bargeInConfig.provider_output_suppress_extend_ms ?? 600}
                                        onChange={(e) => updateBargeInConfig('provider_output_suppress_extend_ms', parseInt(e.target.value))}
                                        tooltip="While caller keeps speaking after a barge-in, extend suppression so agent doesn’t resume too early."
                                    />
                                    <FormInput
                                        label="Chunk Extend (ms)"
                                        type="number"
                                        value={bargeInConfig.provider_output_suppress_chunk_extend_ms ?? 250}
                                        onChange={(e) => updateBargeInConfig('provider_output_suppress_chunk_extend_ms', parseInt(e.target.value))}
                                        tooltip="While suppressed, extend suppression when provider chunks keep arriving (prevents tail audio from restarting output)."
                                    />
                                </div>
                            </div>

                            <div className="space-y-4">
                                <div className="text-sm font-medium">Pipeline / local_hybrid mode</div>
                                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-6">
                                    <FormSwitch
                                        label="Enable TALK_DETECT"
                                        description="Use Asterisk TALK_DETECT for robust barge-in during local file playback."
                                        tooltip="Recommended for local_hybrid: Asterisk DSP detects caller speech even during ARI file playback."
                                        checked={bargeInConfig.pipeline_talk_detect_enabled ?? true}
                                        onChange={(e) => updateBargeInConfig('pipeline_talk_detect_enabled', e.target.checked)}
                                    />
                                    <FormInput
                                        label="Pipeline Min Duration (ms)"
                                        type="number"
                                        value={bargeInConfig.pipeline_min_ms ?? 120}
                                        onChange={(e) => updateBargeInConfig('pipeline_min_ms', parseInt(e.target.value))}
                                        tooltip="Pipeline-specific minimum speech duration (more sensitive than provider-owned mode)."
                                    />
                                    <FormInput
                                        label="Pipeline Energy Threshold"
                                        type="number"
                                        value={bargeInConfig.pipeline_energy_threshold ?? 300}
                                        onChange={(e) => updateBargeInConfig('pipeline_energy_threshold', parseInt(e.target.value))}
                                        tooltip="Pipeline-specific energy threshold (more sensitive than provider-owned mode)."
                                    />
                                    <FormInput
                                        label="TALK_DETECT Silence (ms)"
                                        type="number"
                                        value={bargeInConfig.pipeline_talk_detect_silence_ms ?? 1200}
                                        onChange={(e) => updateBargeInConfig('pipeline_talk_detect_silence_ms', parseInt(e.target.value))}
                                        tooltip="Asterisk TALK_DETECT(set) silence threshold in ms. Higher treats more audio as ‘silence’."
                                    />
                                    <FormInput
                                        label="TALK_DETECT Talking Threshold"
                                        type="number"
                                        value={bargeInConfig.pipeline_talk_detect_talking_threshold ?? 256}
                                        onChange={(e) => updateBargeInConfig('pipeline_talk_detect_talking_threshold', parseInt(e.target.value))}
                                        tooltip="Asterisk TALK_DETECT(set) talking threshold (DSP energy). Higher requires louder speech to trigger."
                                    />
                                </div>
                            </div>
                        </div>
                    </details>
                </div>
            </ConfigSection>

    </>;
}
