import {ProviderFormSection} from './ProviderSettingsSections';
import { Field, Select, TextInput, Toggle } from '@/components/ui';
import { modelOptions, modelIds, providerDefault } from '../../../config/providerCatalog';
import ConnectionRecoveryFields from './ConnectionRecoveryFields';
import React from 'react';
import { Info, Mic } from 'lucide-react';
import ProviderCredentialsCard, { applyCredentialPatch } from './ProviderCredentialsCard';
import OutputResamplerField from './OutputResamplerField';

interface ElevenLabsProviderFormProps {
    config: any;
    onChange: (newConfig: any) => void;
    providerKey?: string;
}

const ElevenLabsProviderForm: React.FC<ElevenLabsProviderFormProps> = ({ config, onChange, providerKey }) => {
    const handleChange = (field: string, value: any) => {
        onChange({ ...config, [field]: value });
    };

    // Determine mode based on type or presence of agent_id
    // type: 'full' indicates Conversational Agent (matches GenericProviderForm pattern)
    // agent_id also indicates Agent mode
    // Otherwise defaults to TTS mode
    const mode = config.mode || ((config.agent_id || config.type === 'full' || config.type === 'elevenlabs_agent') ? 'agent' : 'tts');

    const handleModeChange = (newMode: 'agent' | 'tts') => {
        if (newMode === 'agent') {
            // Switch to Agent: keep agent_id if exists, clear voice_id
            const { voice_id, model_id, ...rest } = config;
            onChange({ ...rest, mode: 'agent', type: 'elevenlabs_agent' });
        } else {
            // Switch to TTS: keep voice_id if exists, clear agent_id AND
            // any per-instance agent_id_file. Leaving agent_id_file behind
            // would persist a stale credential reference pointing at an
            // agent-id file that's no longer relevant in TTS mode (and may
            // cause the engine to fail provider validation).
            const { agent_id, agent_id_file, ...rest } = config;
            onChange({ ...rest, mode: 'tts', type: 'elevenlabs' });
        }
    };

    return (
        <div className="space-y-6">
            <ProviderFormSection tab="connection"><div>
                <h4 className="font-semibold mb-3">Credentials</h4>
                <div className="space-y-3">
                    <ProviderCredentialsCard
                        providerKey={providerKey}
                        credentialType="api-key"
                        label="ElevenLabs API Key"
                        placeholder="xi-..."
                        envVarFallback="ELEVENLABS_API_KEY"
                        inlineValue={config.api_key}
                        onConfigPatch={(patch) => applyCredentialPatch(patch, onChange)}
                        helpText={
                            <>
                                Find your key in the{' '}
                                <a
                                    href="https://elevenlabs.io/app/settings/api-keys"
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="text-primary hover:underline"
                                >
                                    ElevenLabs Console
                                </a>
                                .
                            </>
                        }
                    />
                    {mode === 'agent' && (
                        <ProviderCredentialsCard
                            providerKey={providerKey}
                            credentialType="agent-id"
                            label="ElevenLabs Agent ID"
                            placeholder="agent_..."
                            envVarFallback="ELEVENLABS_AGENT_ID"
                            inlineValue={config.agent_id}
                            onConfigPatch={(patch) => applyCredentialPatch(patch, onChange)}
                            helpText="The Agent ID identifies which Conversational AI agent to use."
                        />
                    )}
                </div>
            </div></ProviderFormSection>

            {/* Mode Selection */}
            <div className="space-y-2">
                <ProviderFormSection tab="connection"><div className="flex items-center gap-1.5">
                    <Field className="text-sm font-medium" label={<>Provider Mode</>} help={
                            <>
                                <strong>Provider Mode</strong> — selects how ElevenLabs participates in the call. This is the most important setting on this form: it changes which fields are required and how audio is routed.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li><strong>Conversational Agent</strong> — full-agent mode (<code>type: elevenlabs_agent</code>). ElevenLabs handles STT + LLM + TTS end-to-end using a pre-built agent from the ElevenLabs dashboard. Requires an <code>agent_id</code>. Voice, system prompt, tools, and model are all configured in the ElevenLabs UI, not here.</li>
                                    <li><strong>TTS Engine</strong> — modular TTS-only slot (<code>type: elevenlabs</code>). ElevenLabs only synthesizes speech; you pair it with a separate STT (e.g. Deepgram) and LLM (e.g. OpenAI) provider. Requires a <code>voice_id</code>. Use this if you want to mix-and-match providers in a pipeline.</li>
                                </ul>
                                Pricing for both modes is roughly 8-10¢/min.
                            </>
                        } helpLink="https://elevenlabs.io/docs/conversational-ai/overview" helpLinkText="Conversational AI docs"><span/></Field>

                </div></ProviderFormSection>
                <ProviderFormSection tab="connection"><div className="flex gap-4">
                    <Field className="flex items-center gap-2 border p-3 rounded-lg cursor-pointer hover:bg-accent has-[:checked]:bg-accent has-[:checked]:border-primary" label="Conversational Agent" help="Use ElevenLabs as the complete speech recognition, language and voice agent."><TextInput
                            type="radio"
                            name="elevenlabs_mode"
                            value="agent"
                            checked={mode === 'agent'}
                            onChange={() => handleModeChange('agent')}
                            className="w-4 h-4"
                        /><div>

                            <span className="block text-xs text-muted-foreground">End-to-end (STT+LLM+TTS)</span>
                        </div></Field>
                    <Field className="flex items-center gap-2 border p-3 rounded-lg cursor-pointer hover:bg-accent has-[:checked]:bg-accent has-[:checked]:border-primary" label="TTS Engine" help="Use ElevenLabs only for speech synthesis in a modular pipeline."><TextInput
                            type="radio"
                            name="elevenlabs_mode"
                            value="tts"
                            checked={mode === 'tts'}
                            onChange={() => handleModeChange('tts')}
                            className="w-4 h-4"
                        /><div>

                            <span className="block text-xs text-muted-foreground">Text-to-Speech Only</span>
                        </div></Field>
                </div></ProviderFormSection>
            </div>

            {/* Agent Mode Info */}
            {mode === 'agent' && (
                <ProviderFormSection tab="models"><div className="bg-blue-50/50 dark:bg-blue-900/10 p-4 rounded-md border border-blue-100 dark:border-blue-900/20">
                    <div className="flex items-start gap-3">
                        <Info className="w-5 h-5 text-blue-600 dark:text-blue-400 mt-0.5 flex-shrink-0" />
                        <div className="text-sm text-blue-800 dark:text-blue-300">
                            <p className="font-semibold mb-1">ElevenLabs Conversational AI</p>
                            <p className="text-blue-700 dark:text-blue-400">
                                Uses a pre-configured agent from your ElevenLabs dashboard.
                                Voice, system prompt, and LLM are managed by ElevenLabs.
                            </p>
                        </div>
                    </div>
                </div></ProviderFormSection>
            )}

            {/* TTS Mode Info */}
            {mode === 'tts' && (
                <ProviderFormSection tab="models"><div className="bg-purple-50/50 dark:bg-purple-900/10 p-4 rounded-md border border-purple-100 dark:border-purple-900/20">
                    <div className="flex items-start gap-3">
                        <Mic className="w-5 h-5 text-purple-600 dark:text-purple-400 mt-0.5 flex-shrink-0" />
                        <div className="text-sm text-purple-800 dark:text-purple-300">
                            <p className="font-semibold mb-1">ElevenLabs TTS</p>
                            <p className="text-purple-700 dark:text-purple-400">
                                Uses ElevenLabs for high-quality speech synthesis.
                                Combine this with other modular providers (e.g., OpenAI LLM, Deepgram STT) in a pipeline.
                            </p>
                        </div>
                    </div>
                </div></ProviderFormSection>
            )}

            {/* Agent Configuration */}
            {mode === 'agent' && (
                <ProviderFormSection tab="models"><div>
                    <h4 className="font-semibold mb-3">Agent Details</h4>
                    <div className="space-y-4">
                        {/* Tools Hint */}
                        <div className="text-xs text-muted-foreground p-3 bg-muted rounded">
                            <strong>Note:</strong> Ensure client tools (hangup_call, etc.) are defined in the ElevenLabs dashboard for this agent.
                        </div>
                    </div>
                </div></ProviderFormSection>
            )}

            {/* TTS Configuration */}
            {mode === 'tts' && (
                <ProviderFormSection tab="models"><div>
                    <h4 className="font-semibold mb-3">Voice Settings</h4>
                    <div className="space-y-4">
                        <div className="space-y-2">
                            <Field
                                label={<>Voice ID
                                <span className="text-destructive ml-1">*</span></>}
                                help={
                                    <>
                                        <strong>Voice ID</strong> — the UUID-like identifier of the ElevenLabs voice used to synthesize speech. Found in the Voice Lab (each voice card has a copy-ID button).
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Default <code>21m00Tcm4TlvDq8ikWAM</code> is "Rachel" — a stock English voice.</li>
                                            <li>You can also use Voice IDs from voices you've cloned in the ElevenLabs dashboard.</li>
                                            <li>Voice cloning quality and language support depend on your ElevenLabs plan.</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://elevenlabs.io/app/voice-lab"
                                helpLinkText="Voice Lab"
                            >
                                <TextInput
                                    type="text"
                                    className="font-mono"
                                    value={config.voice_id || '21m00Tcm4TlvDq8ikWAM'}
                                    onChange={(e) => handleChange('voice_id', e.target.value)}
                                    placeholder="e.g. 21m00Tcm4TlvDq8ikWAM"
                                />
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                Provide a Voice ID from the <a href="https://elevenlabs.io/app/voice-lab" target="_blank" rel="noreferrer" className="text-primary underline">Voice Lab</a>.
                            </p>
                        </div>

                        <Field
                            label="Model ID"
                            help={
                                <>
                                    <strong>Model ID</strong> — which ElevenLabs TTS model synthesizes audio. Latency and quality trade off against each other.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li><code>eleven_flash_v2_5</code> — lowest latency (~75 ms), recommended for realtime telephony.</li>
                                        <li><code>eleven_turbo_v2_5</code> — deprecated; prefer Flash v2.5 (32 languages).</li>
                                        <li><code>eleven_multilingual_v2</code> — 29 languages, highest quality but slower.</li>
                                        <li><code>eleven_v4</code> / <code>eleven_v4_turbo</code> — expressive synthesis with stability and similarity only.</li>
                                        <li><code>eleven_v3</code> — expressive synthesis with discrete stability only.</li>
                                    </ul>
                                </>
                            }
                            helpLink="https://elevenlabs.io/docs/models"
                            helpLinkText="ElevenLabs models"
                            className="space-y-2"
                        >
                            <Select
                                value={config.model_id || providerDefault('elevenlabs', 'model_id')}
                                onChange={(e) => handleChange('model_id', e.target.value)}
                            >
                                {config.model_id && !modelIds('elevenlabs', 'tts').includes(config.model_id) && <option value={config.model_id}>{config.model_id} (configured; verify availability)</option>}
                                {modelOptions('elevenlabs', 'tts').map(model => <option key={model.value} value={model.value}>{model.label}</option>)}
                            </Select>
                        </Field>

                        <div className="space-y-2">
                            <div className="flex items-center gap-1.5">
                                <Field className="text-sm font-medium" label={<>Stability (0.0 - 1.0)</>} help={
                                        <>
                                            <strong>Stability</strong> — controls how consistent the voice sounds across utterances.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><strong>Higher (0.7-1.0)</strong> — very consistent and predictable, but can sound flat/monotone.</li>
                                                <li><strong>Lower (0.0-0.4)</strong> — more expressive and emotional, but may drift or produce artifacts on long output.</li>
                                                <li><strong>0.5</strong> (default) — balanced for most telephony use cases.</li>
                                            </ul>
                                        </>
                                    } helpLink="https://elevenlabs.io/docs/api-reference/voices/settings/get" helpLinkText="Voice settings reference"><span/></Field>

                            </div>
                            {(config.model_id ?? providerDefault('elevenlabs', 'model_id')) === 'eleven_v3' ? (
                                <Select aria-label="Stability" value={config.stability ?? 0.5} onChange={event => handleChange('stability', Number(event.target.value))}>
                                    {config.stability !== undefined && ![0, 0.5, 1].includes(Number(config.stability)) && <option value={config.stability}>{config.stability} (incompatible configured value)</option>}
                                    <option value={0}>0 — Creative</option><option value={0.5}>0.5 — Natural</option><option value={1}>1 — Robust</option>
                                </Select>
                            ) : <TextInput aria-label="Stability" type="number" step="0.1" min="0" max="1" value={config.stability ?? 0.5} onChange={event => handleChange('stability', Number(event.target.value))} />}
                            {(config.model_id ?? '') === 'eleven_v3' && <p className="text-xs text-muted-foreground">Eleven v3 accepts stability 0, 0.5, or 1. Speaker boost does not apply to this model.</p>}
                            <p className="text-xs text-muted-foreground">
                                Voice consistency. Higher = more stable, lower = more expressive/variable.
                            </p>
                        </div>

                        <div className="space-y-2">
                            <Field
                                label="Similarity Boost (0.0 - 1.0)"
                                help={
                                    <>
                                        <strong>Similarity Boost</strong> — how closely the synthesized audio should match the original voice sample (especially relevant for cloned voices).
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><strong>Higher (0.75-1.0)</strong> — sticks tightly to the source voice; cleaner for cloned voices but may amplify recording artifacts.</li>
                                            <li><strong>Lower (0.0-0.5)</strong> — more creative latitude; may sound less like the source.</li>
                                            <li><strong>0.75</strong> (default) — works well for most stock voices.</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://elevenlabs.io/docs/api-reference/voices/settings/get"
                                helpLinkText="Voice settings reference"
                            >
                                <TextInput
                                    type="number"
                                    step="0.1"
                                    min="0"
                                    max="1"
                                    disabled={config.model_id === 'eleven_v3'}
                                    value={config.similarity_boost ?? 0.75}
                                    onChange={(e) => handleChange('similarity_boost', parseFloat(e.target.value))}
                                />
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                Voice clarity vs. creativity. Higher = closer to original voice.
                            </p>
                        </div>
                    </div>
                </div></ProviderFormSection>
            )}

            {/* Authentication */}
            <ProviderFormSection tab="connection"><div>
                <h4 className="font-semibold mb-3">Authentication</h4>
                <div className="bg-amber-50/30 dark:bg-amber-900/10 p-3 rounded-md border border-amber-200 dark:border-amber-900/30 mb-3">
                    <p className="text-sm text-amber-800 dark:text-amber-300">
                        <strong>⚠️ Required:</strong> Set <code className="bg-amber-100 dark:bg-amber-900/50 px-1 rounded">ELEVENLABS_API_KEY</code> in your <strong>.env file</strong>.
                    </p>
                </div>
            </div></ProviderFormSection>

            <ProviderFormSection tab="audio"><div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="space-y-2">
                    <Field
                        label="Asterisk Input Sample Rate (Hz)"
                        help={
                            <>
                                <strong>Asterisk Input Sample Rate</strong> — sample rate of caller audio arriving from Asterisk.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li><strong>8000 Hz</strong> — shipped baseline for μ-law telephony.</li>
                                    <li>This describes the wire-facing input. The engine separately converts it to ElevenLabs' provider-native format below.</li>
                                </ul>
                            </>
                        }
                    >
                        <TextInput
                            type="number"
                            value={config.input_sample_rate_hz || 8000}
                            onChange={(e) => handleChange('input_sample_rate_hz', parseInt(e.target.value))}
                        />
                    </Field>
                    <p className="text-xs text-muted-foreground">
                        Asterisk-facing caller audio. Standard telephony uses 8000 Hz.
                    </p>
                </div>
                <div className="space-y-2">
                    <Field
                        label="ElevenLabs Input Sample Rate (Hz)"
                        help={
                            <>
                                <strong>ElevenLabs Input Sample Rate</strong> — provider-native PCM rate sent to the ElevenLabs Conversational Agent after engine conversion.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li><strong>16000 Hz</strong> — shipped and recommended provider-native rate.</li>
                                    <li>This is independent of the 8 kHz Asterisk input above.</li>
                                </ul>
                            </>
                        }
                    >
                        <TextInput
                            type="number"
                            value={config.provider_input_sample_rate_hz || 16000}
                            onChange={(e) => handleChange('provider_input_sample_rate_hz', parseInt(e.target.value))}
                        />
                    </Field>
                    <p className="text-xs text-muted-foreground">
                        Provider-native PCM input sent to ElevenLabs. Baseline: 16000 Hz.
                    </p>
                </div>
                <div className="space-y-2">
                    <Field
                        label="Output Sample Rate (Hz)"
                        help={
                            <>
                                <strong>Output Sample Rate</strong> — sample rate of synthesized audio returned from ElevenLabs.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li><strong>8000 Hz</strong> — native telephony rate (μ-law @ 8 kHz); least transcoding, lowest bandwidth, slightly lower fidelity.</li>
                                    <li><strong>16000 Hz</strong> — good balance; resampled to 8 kHz by Asterisk for the SIP leg.</li>
                                    <li><strong>22050 Hz</strong> or higher — best quality, but extra resampling overhead for a phone call.</li>
                                </ul>
                                For voice calls, 16000 Hz is the typical sweet spot.
                            </>
                        }
                    >
                        <TextInput
                            type="number"
                            value={config.output_sample_rate_hz || 16000}
                            onChange={(e) => handleChange('output_sample_rate_hz', parseInt(e.target.value))}
                        />
                    </Field>
                    <p className="text-xs text-muted-foreground">
                        TTS output sample rate. 16000 Hz or 22050 Hz typical.
                    </p>
                </div>
                <div className="md:col-span-2">
                    <OutputResamplerField
                        value={config.output_resampler}
                        sourceRate={config.output_sample_rate_hz || 16000}
                        targetRate={config.target_sample_rate_hz || 8000}
                        onChange={(value) => handleChange('output_resampler', value)}
                    />
                </div>
            </div></ProviderFormSection>

            <ProviderFormSection tab="connection"><div className="flex items-center space-x-2">
                <Toggle
                    role="checkbox"
                    id="enabled"
                    checked={config.enabled ?? true}
                    onChange={(e) => handleChange('enabled', e.target.checked)}
                />
                <Field htmlFor="enabled" className="text-sm font-medium" label={<>Enabled</>} help={
                        <>
                            <strong>Enabled</strong> — when off, this provider entry is loaded but skipped at call time. Useful for keeping a configured provider around without routing traffic to it (e.g. during A/B tests or while debugging another provider).
                        </>
                    }><span/></Field>

            </div></ProviderFormSection>

            {mode === 'agent' && <ProviderFormSection tab="advanced"><ConnectionRecoveryFields config={config} onChange={onChange} /></ProviderFormSection>}
        </div>
    );
};

export default ElevenLabsProviderForm;
