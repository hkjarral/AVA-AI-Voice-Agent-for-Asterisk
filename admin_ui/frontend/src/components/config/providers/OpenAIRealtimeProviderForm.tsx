import ProviderCatalogNotice from './ProviderCatalogNotice';
import { modelOptions, modelIds, providerDefault, providerVoices } from '../../../config/providerCatalog';
import ConnectionRecoveryFields from './ConnectionRecoveryFields';
import React from 'react';
import ProviderCredentialsCard, { applyCredentialPatch } from './ProviderCredentialsCard';
import HelpTooltip from '../../ui/HelpTooltip';
import OutputResamplerField from './OutputResamplerField';
import { enforceOpenAIRealtimeGaAudioContract } from '../../../utils/providerAudioContracts';

// Generated from the verified provider catalog; explicit configured values are preserved.
const OPENAI_REALTIME_MODELS = modelOptions('openai_realtime', 'realtime');

// Known sunset preview model aliases — values OpenAI removed on 2026-05-07.
// The legacy banner / "Custom (legacy — will not connect)" optgroup only
// flags values matching one of these patterns. Operators pinning compatible-
// gateway models or specialty Realtime IDs (gpt-realtime-translate /
// gpt-realtime-whisper) won't be incorrectly warned that their YAML override
// is broken (Codex P2 on PR #398).
const OPENAI_REALTIME_SUNSET_PREFIXES = [
    'gpt-4o-realtime-preview',
    'gpt-4o-mini-realtime-preview',
];

const isSunsetPreviewModel = (model: string | undefined): boolean => {
    if (!model) return false;
    return OPENAI_REALTIME_SUNSET_PREFIXES.some(prefix => model.startsWith(prefix));
};

const OPENAI_REALTIME_VOICES = providerVoices('openai_realtime', 'realtime').map(voice => ({ value: voice.id, label: voice.label }));

interface OpenAIRealtimeProviderFormProps {
    config: any;
    onChange: (newConfig: any) => void;
    providerKey?: string;
}

const OpenAIRealtimeProviderForm: React.FC<OpenAIRealtimeProviderFormProps> = ({ config, onChange, providerKey }) => {
    const handleChange = (field: string, value: any) => {
        onChange({ ...config, [field]: value });
    };

    const handleNestedChange = (parent: string, field: string, value: any) => {
        onChange({
            ...config,
            [parent]: {
                ...(parent === 'turn_detection' && !config.turn_detection
                    ? { type: 'server_vad', threshold: 0.5, silence_duration_ms: 500, prefix_padding_ms: 300 }
                    : {}),
                ...config[parent],
                [field]: value,
            },
        });
    };

    const responseModalitiesValue = Array.isArray(config.response_modalities)
        ? config.response_modalities.join(',')
        : (typeof config.response_modalities === 'string' && config.response_modalities
            ? config.response_modalities
            : 'audio');
    const isGaApi = String(config.api_version || 'ga').toLowerCase() === 'ga';
    const turnDetectionType = config.turn_detection?.type || 'server_vad';
    const isSemanticVad = turnDetectionType === 'semantic_vad';
    const unsupportedTurnDetection = !['server_vad', 'semantic_vad'].includes(turnDetectionType);

    return (
        <div className="space-y-6">
            <div>
                <h4 className="font-semibold mb-3">Credentials</h4>
                <ProviderCredentialsCard
                    providerKey={providerKey}
                    credentialType="api-key"
                    label="OpenAI API Key"
                    placeholder="sk-..."
                    envVarFallback="OPENAI_API_KEY"
                    inlineValue={config.api_key}
                    onConfigPatch={(patch) => applyCredentialPatch(patch, onChange)}
                    helpText={
                        <>
                            Find your key at{' '}
                            <a
                                href="https://platform.openai.com/api-keys"
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-primary hover:underline"
                            >
                                platform.openai.com/api-keys
                            </a>
                            . Per-instance keys override the env var fallback.
                        </>
                    }
                />
            </div>

            <div>
                <h4 className="font-semibold mb-3">API Endpoint</h4>
                <div className="space-y-2">
                    <div className="flex items-center gap-1.5">
                        <label className="text-sm font-medium">
                            Realtime Base URL
                            <span className="text-xs text-muted-foreground ml-2">(base_url)</span>
                        </label>
                        <HelpTooltip
                            content={
                                <>
                                    <strong>Realtime Base URL</strong> — WebSocket endpoint the engine connects to.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li><code>wss://api.openai.com/v1/realtime</code> — OpenAI default</li>
                                        <li>Override for Azure OpenAI Realtime or a self-hosted compatible gateway</li>
                                        <li>Must be a <code>wss://</code> URL — plain HTTPS will fail the handshake</li>
                                    </ul>
                                </>
                            }
                            link="https://platform.openai.com/docs/guides/realtime"
                            linkText="OpenAI Realtime docs"
                        />
                    </div>
                    <input
                        type="text"
                        className="w-full p-2 rounded border border-input bg-background"
                        value={config.base_url || 'wss://api.openai.com/v1/realtime'}
                        onChange={(e) => handleChange('base_url', e.target.value)}
                        placeholder="wss://api.openai.com/v1/realtime"
                    />
                    <p className="text-xs text-muted-foreground">
                        WebSocket endpoint for OpenAI Realtime API. Change for Azure OpenAI or compatible services.
                    </p>
                </div>
            </div>

            <div>
                <h4 className="font-semibold mb-3">API Version & Project</h4>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Realtime API Version</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>API Version</strong> — selects the OpenAI Realtime API surface.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>ga</code> — the only supported value. Omits the <code>OpenAI-Beta</code> header; uses the GA <code>gpt-realtime</code> model family.</li>
                                            <li><code>beta</code> — retained for forward-compat / debugging only. OpenAI sunset the Beta Realtime API on 2026-05-12; setting this value will fail with <code>beta_api_shape_disabled</code>.</li>
                                        </ul>
                                    </>
                                }
                                link="https://developers.openai.com/api/docs/deprecations"
                                linkText="OpenAI deprecations"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.api_version || 'ga'}
                            onChange={(e) => {
                                const apiVersion = e.target.value;
                                // Switching to GA: preserve the current model only if it's
                                // already a valid GA selection (gpt-realtime, gpt-realtime-1.5,
                                // gpt-realtime-2, gpt-realtime-mini). Otherwise seed
                                // gpt-realtime so operators coming from a sunset preview value
                                // don't carry the broken model literal into the GA path
                                // (CodeRabbit nit on PR #398). Switching to beta leaves the
                                // model alone so an operator debugging beta keeps their
                                // pinned value.
                                if (apiVersion === 'ga') {
                                    const isGaModel = OPENAI_REALTIME_MODELS.some(m => m.value === config.model);
                                    onChange(enforceOpenAIRealtimeGaAudioContract({
                                        ...config,
                                        api_version: apiVersion,
                                        model: isGaModel ? config.model : providerDefault('openai_realtime', 'model'),
                                    }));
                                } else {
                                    onChange({ ...config, api_version: apiVersion });
                                }
                            }}
                        >
                            <option value="ga">GA (default)</option>
                            <option value="beta">Beta (sunset 2026-05-12 — will not connect)</option>
                        </select>
                        <p className="text-xs text-muted-foreground">
                            <strong>GA</strong> is the only supported value as of 2026-05-12. The <code>beta</code> option is retained so operators with legacy YAML overrides see their pinned state — calls will fail at OpenAI until the override is removed.
                        </p>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">
                                Project ID
                                <span className="text-xs text-muted-foreground ml-2">(optional)</span>
                            </label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Project ID</strong> — optional OpenAI project scope, sent as <code>OpenAI-Project</code> header.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Routes usage and billing to a specific project under your org</li>
                                            <li>Format <code>proj_...</code></li>
                                            <li>Leave blank to use the API key's default project</li>
                                        </ul>
                                    </>
                                }
                                link="https://platform.openai.com/settings/organization/general"
                                linkText="OpenAI project settings"
                            />
                        </div>
                        <input
                            type="text"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.project_id || ''}
                            onChange={(e) => handleChange('project_id', e.target.value || null)}
                            placeholder="proj_..."
                        />
                        <p className="text-xs text-muted-foreground">
                            OpenAI Project ID for usage tracking. Find it at{' '}
                            <a
                                href="https://platform.openai.com/settings/organization/general"
                                target="_blank"
                                rel="noopener noreferrer"
                                className="text-blue-500 hover:underline"
                            >
                                platform.openai.com/settings
                            </a>
                        </p>
                    </div>
                </div>
            </div>

            <div>
                <h4 className="font-semibold mb-3">Model & Voice</h4>
                {/* Diagnostic banner for operators with a YAML-pinned legacy preview
                    model. We do NOT auto-rewrite their YAML — that's too invasive —
                    but we make the broken state highly visible above the form so the
                    cause of the call failure isn't a mystery. Banner only renders
                    when config.model is set to a value not in the GA catalog. */}
                {isSunsetPreviewModel(config.model) && (
                    <div className="mb-3 p-3 rounded border border-yellow-500/40 bg-yellow-500/10 text-sm">
                        <strong className="text-yellow-700 dark:text-yellow-300">⚠ Legacy preview model pinned.</strong>
                        {' '}This provider's <code>model</code> field is set to <code>{config.model}</code>, which OpenAI removed on 2026-05-07. Calls using this configuration will fail with <code>model_not_found</code>. Select a current GA model from the dropdown below to migrate. See <a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/MIGRATION.md" target="_blank" rel="noopener noreferrer" className="text-blue-500 hover:underline">MIGRATION.md</a> for context.
                    </div>
                )}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Model</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Model</strong> — which Realtime model the WebSocket connects to. Current supported choices:
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            {OPENAI_REALTIME_MODELS.map(model => <li key={model.value}><code>{model.value}</code>{model.label.includes('deprecated') ? ' — deprecated; choose a current model before retirement' : ''}</li>)}
                                        </ul>
                                        Preview models (<code>gpt-4o-realtime-preview-*</code>) were removed by OpenAI on 2026-05-07 — pinned values render in a "Custom (legacy)" optgroup but will not connect.
                                    </>
                                }
                                link="https://developers.openai.com/api/docs/models/gpt-realtime"
                                linkText="OpenAI Realtime models"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.model || providerDefault('openai_realtime', 'model')}
                            onChange={(e) => handleChange('model', e.target.value)}
                        >
                            <optgroup label="GA Models">
                                {OPENAI_REALTIME_MODELS.map((m) => (
                                    <option key={m.value} value={m.value}>{m.label}</option>
                                ))}
                            </optgroup>
                            {config.model && !OPENAI_REALTIME_MODELS.some(m => m.value === config.model) && (
                                <optgroup label={
                                    isSunsetPreviewModel(config.model)
                                        ? 'Custom (legacy preview model — will not connect)'
                                        : 'Custom (YAML override — not in GA catalog)'
                                }>
                                    <option value={config.model}>{config.model}</option>
                                </optgroup>
                            )}
                        </select>
                            <ProviderCatalogNotice provider="openai_realtime" model={config.model ?? providerDefault('openai_realtime', 'model')} />
                    </div>

                    <div className="space-y-2">
                        <label htmlFor="openai-realtime-reasoning" className="text-sm font-medium">Reasoning Effort</label>
                        <select id="openai-realtime-reasoning" className="w-full p-2 rounded border border-input bg-background" disabled={!String(config.model ?? providerDefault('openai_realtime', 'model')).startsWith('gpt-realtime-2')} value={config.reasoning_effort ?? ''} onChange={event => handleChange('reasoning_effort', event.target.value || null)}>
                            <option value="">Provider default</option>
                            {['minimal', 'low', 'medium', 'high', 'xhigh'].map(value => <option key={value} value={value}>{value}</option>)}
                        </select>
                        <p className="text-xs text-muted-foreground">GPT Realtime 2 family only. Higher effort can increase latency. An existing value is preserved and omitted for older models.</p>
                    </div>
                    <div className="space-y-2">
                        <label htmlFor="openai-realtime-input-transcription" className="text-sm font-medium">Input Transcription Model</label>
                        <select id="openai-realtime-input-transcription" className="w-full p-2 rounded border border-input bg-background" value={config.input_transcription_model ?? providerDefault('openai_realtime', 'input_transcription_model')} onChange={event => handleChange('input_transcription_model', event.target.value)}>
                            {config.input_transcription_model && !modelIds('openai_realtime', 'stt').includes(config.input_transcription_model) && <option value={config.input_transcription_model}>{config.input_transcription_model} (configured)</option>}
                            {modelOptions('openai_realtime', 'stt').map(model => <option key={model.value} value={model.value}>{model.label}</option>)}
                        </select>
                        <p className="text-xs text-muted-foreground">Transcribes caller speech for history and tools; the Realtime model still handles the audio conversation. Test names and numbers after changing it.</p>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Default Voice</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Default Voice</strong> — speaker identity used for synthesized audio. 10 voices total, sourced from OpenAI's <code>session.update</code> accepted-values set. Agents can override this per agent (Agents page); this value is the fallback when an agent doesn't set its own voice.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>cedar</code> and <code>marin</code> — Realtime-exclusive voices added 2026-05-14 with the Realtime API GA launch</li>
                                            <li>Voice identity stays consistent across the call; pick one matching the agent's persona</li>
                                            <li>Voice availability may depend on the model selected; if a chosen voice is rejected on session.update, switch back to <code>alloy</code> (universally accepted)</li>
                                        </ul>
                                    </>
                                }
                                link="https://developers.openai.com/api/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.voice || 'alloy'}
                            onChange={(e) => handleChange('voice', e.target.value)}
                        >
                            <optgroup label="Realtime Voices">
                                {OPENAI_REALTIME_VOICES.map((v) => (
                                    <option key={v.value} value={v.value}>{v.label}</option>
                                ))}
                            </optgroup>
                            {config.voice && !OPENAI_REALTIME_VOICES.some(v => v.value === config.voice) && (
                                <optgroup label="Custom (non-catalog voice ID)">
                                    <option value={config.voice}>{config.voice}</option>
                                </optgroup>
                            )}
                        </select>
                    </div>

                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Temperature</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Temperature</strong> — randomness of token sampling.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>0.6</code> — task-focused, consistent (recommended for scripted agents)</li>
                                            <li><code>0.8</code> — OpenAI default, balanced</li>
                                            <li><code>1.0+</code> — more creative, less predictable</li>
                                        </ul>
                                        Note: Realtime API constrains the valid range; very low values may be rejected.
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <input
                            type="number"
                            step="0.1"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.temperature || 0.8}
                            onChange={(e) => handleChange('temperature', parseFloat(e.target.value))}
                        />
                    </div>

                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Max Response Tokens</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>max_response_output_tokens</strong> — cap on a single assistant response.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>4096</code> — default, plenty for normal turns</li>
                                            <li><code>1024</code>–<code>2048</code> — keeps the agent terse on phone calls</li>
                                            <li><code>inf</code> not supported — set a finite ceiling to prevent runaway billing</li>
                                        </ul>
                                        Telephony users typically want shorter responses; lower this to enforce brevity.
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.max_response_output_tokens || 4096}
                            onChange={(e) => handleChange('max_response_output_tokens', parseInt(e.target.value))}
                        />
                    </div>
                </div>

                <div className="space-y-2 mt-4">
                    <div className="flex items-center gap-1.5">
                        <label className="text-sm font-medium">System Instructions</label>
                        <HelpTooltip
                            content={
                                <>
                                    <strong>System Instructions</strong> — the persona / behavior prompt sent at session start.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li>Defines role, tone, escalation rules, allowed topics</li>
                                        <li>For phone agents: instruct brevity, ask one question at a time, no markdown</li>
                                        <li>Include explicit handoff/transfer triggers if you wire tools to them</li>
                                        <li>Changes here apply on the next call, not mid-session</li>
                                    </ul>
                                </>
                            }
                            link="https://platform.openai.com/docs/guides/realtime"
                            linkText="OpenAI Realtime docs"
                        />
                    </div>
                    <textarea
                        className="w-full p-2 rounded border border-input bg-background min-h-[100px] font-mono text-sm"
                        value={config.instructions || ''}
                        onChange={(e) => handleChange('instructions', e.target.value)}
                        placeholder="You are a helpful assistant..."
                    />
                </div>

                <div className="space-y-4 mt-4">
                    <h4 className="font-semibold text-sm border-b pb-2">Turn Detection (VAD)</h4>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        <div className="space-y-2">
                            <div className="flex items-center gap-1.5">
                                <label htmlFor="openai-turn-detection" className="text-sm font-medium">Type</label>
                                <HelpTooltip
                                    content={
                                        <>
                                            <strong>Turn Detection Type</strong> — how the model decides the user is done speaking.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>server_vad</code> — detects turns using volume and silence; preserves existing call behavior.</li>
                                                <li><code>semantic_vad</code> — estimates whether the caller has finished speaking; may wait longer on hesitant speech. Requires GA.</li>
                                            </ul>
                                            Push to Talk is unsupported for AVA telephone calls.
                                        </>
                                    }
                                    link="https://platform.openai.com/docs/guides/realtime"
                                    linkText="OpenAI Realtime docs"
                                />
                            </div>
                            <select
                                id="openai-turn-detection"
                                className="w-full p-2 rounded border border-input bg-background"
                                value={turnDetectionType}
                                onChange={(e) => handleNestedChange('turn_detection', 'type', e.target.value)}
                            >
                                <option value="server_vad">Server VAD</option>
                                <option value="semantic_vad" disabled={!isGaApi}>Semantic VAD</option>
                                {unsupportedTurnDetection && <option value={turnDetectionType} disabled>Unsupported saved mode: {turnDetectionType}</option>}
                            </select>
                            {unsupportedTurnDetection && <p role="alert" className="text-xs text-destructive">Choose Server VAD or Semantic VAD before saving. Push to Talk is unsupported.</p>}
                        </div>
                        {isSemanticVad ? (
                            <div className="space-y-2">
                                <div className="flex items-center gap-1.5">
                                    <label htmlFor="openai-vad-eagerness" className="text-sm font-medium">Eagerness</label>
                                    <HelpTooltip content="Auto equals Medium. Low waits longer for the caller to continue; High responds sooner. This controls end-of-turn timing, not noise filtering. Server VAD tuning stays saved when switching modes." />
                                </div>
                                <select id="openai-vad-eagerness" className="w-full p-2 rounded border border-input bg-background"
                                    value={config.turn_detection?.eagerness ?? 'auto'}
                                    onChange={e => handleNestedChange('turn_detection', 'eagerness', e.target.value)}>
                                    <option value="auto">Auto (Medium)</option>
                                    <option value="low">Low — more patient</option>
                                    <option value="medium">Medium</option>
                                    <option value="high">High — faster response</option>
                                </select>
                            </div>
                        ) : !unsupportedTurnDetection && (<>
                        <div className="space-y-2">
                            <div className="flex items-center gap-1.5">
                                <label htmlFor="openai-vad-threshold" className="text-sm font-medium">Threshold (0.0 - 1.0)</label>
                                <HelpTooltip
                                    content={
                                        <>
                                            <strong>VAD Threshold</strong> — how confident VAD must be that audio is speech.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>0.3</code>–<code>0.5</code> — sensitive, picks up quiet callers but more false-starts on background noise</li>
                                                <li><code>0.5</code> — default when this setting is omitted</li>
                                                <li><code>0.7</code>–<code>0.9</code> — strict, fewer false triggers but may miss soft speech</li>
                                            </ul>
                                            Tune alongside Silence Duration and Prefix Padding.
                                        </>
                                    }
                                    link="https://platform.openai.com/docs/guides/realtime"
                                    linkText="OpenAI Realtime docs"
                                />
                            </div>
                            <input
                                id="openai-vad-threshold"
                                type="number"
                                step="0.1"
                                min="0" max="1"
                                className="w-full p-2 rounded border border-input bg-background"
                                value={config.turn_detection?.threshold ?? 0.5}
                                onChange={(e) => handleNestedChange('turn_detection', 'threshold', parseFloat(e.target.value))}
                            />
                        </div>
                        <div className="space-y-2">
                            <div className="flex items-center gap-1.5">
                                <label htmlFor="openai-vad-silence" className="text-sm font-medium">Silence Duration (ms)</label>
                                <HelpTooltip
                                    content={
                                        <>
                                            <strong>silence_duration_ms</strong> — how long the caller must stay silent before VAD declares end-of-turn.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>500</code> — snappy responses, but cuts off thinkers ("uhh…")</li>
                                                <li><code>1000</code> — shipped provider template; omitted fields use 200 ms</li>
                                                <li><code>1500</code>–<code>2000</code> — patient, good for older callers or non-native speakers</li>
                                            </ul>
                                            Lower = lower latency; higher = fewer interruptions.
                                        </>
                                    }
                                    link="https://platform.openai.com/docs/guides/realtime"
                                    linkText="OpenAI Realtime docs"
                                />
                            </div>
                            <input
                                id="openai-vad-silence"
                                type="number"
                                min="0" step="1"
                                className="w-full p-2 rounded border border-input bg-background"
                                value={config.turn_detection ? (config.turn_detection.silence_duration_ms ?? 200) : 500}
                                onChange={(e) => handleNestedChange('turn_detection', 'silence_duration_ms', parseInt(e.target.value))}
                            />
                        </div>
                        <div className="space-y-2">
                            <div className="flex items-center gap-1.5">
                                <label htmlFor="openai-vad-prefix" className="text-sm font-medium">Prefix Padding (ms)</label>
                                <HelpTooltip
                                    content={
                                        <>
                                            <strong>prefix_padding_ms</strong> — audio captured before VAD detects speech, included in the user buffer.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>200</code>–<code>300</code> — typical default; preserves consonants at the start of words</li>
                                                <li>Too low: speech sounds clipped ("ello" instead of "hello")</li>
                                                <li>Too high: more idle audio sent to STT, slightly more cost</li>
                                            </ul>
                                        </>
                                    }
                                    link="https://platform.openai.com/docs/guides/realtime"
                                    linkText="OpenAI Realtime docs"
                                />
                            </div>
                            <input
                                id="openai-vad-prefix"
                                type="number"
                                min="0" step="1"
                                className="w-full p-2 rounded border border-input bg-background"
                                value={config.turn_detection ? (config.turn_detection.prefix_padding_ms ?? 200) : 300}
                                onChange={(e) => handleNestedChange('turn_detection', 'prefix_padding_ms', parseInt(e.target.value))}
                            />
                        </div>
                        </>)}
                        <div className="space-y-2">
                            <div className="flex items-center gap-1.5">
                                <label htmlFor="openai-noise-reduction" className="text-sm font-medium">Input Noise Reduction</label>
                                <HelpTooltip content="Optional OpenAI filtering before provider VAD and model input. Off preserves existing behavior. Near field suits close microphones; Far field suits speakerphones or room microphones. Filtering may help false triggers but can suppress quiet speech. Requires GA; other providers and AVA's local VAD are unchanged." />
                            </div>
                            <select id="openai-noise-reduction" className="w-full p-2 rounded border border-input bg-background"
                                value={config.noise_reduction?.type ?? 'off'} disabled={!isGaApi}
                                onChange={e => handleChange('noise_reduction', e.target.value === 'off' ? null : { ...config.noise_reduction, type: e.target.value })}>
                                <option value="off">Off (default)</option>
                                <option value="near_field">Near field</option>
                                <option value="far_field">Far field</option>
                            </select>
                        </div>
                        {config.noise_reduction && (
                            <div className="space-y-2">
                                <div className="flex items-center gap-1.5">
                                    <label htmlFor="openai-noise-strength" className="text-sm font-medium">Noise Reduction Strength (0.0 - 1.0)</label>
                                    <HelpTooltip content="Higher values suppress more noise. Empty uses OpenAI's default of 1 on a new session. Zero is valid. Save provider changes and restart AI Engine after active calls finish." />
                                </div>
                                <input id="openai-noise-strength" type="number" min="0" max="1" step="0.1" disabled={!isGaApi}
                                    className="w-full p-2 rounded border border-input bg-background" placeholder="Default (1)"
                                    value={config.noise_reduction.strength ?? ''}
                                    onChange={e => handleNestedChange('noise_reduction', 'strength', e.target.value === '' ? null : Number(e.target.value))} />
                            </div>
                        )}
                    </div>
                    {!isGaApi && <p role="alert" className="text-xs text-destructive">Semantic VAD and input noise reduction require the GA API. Select GA before enabling these settings.</p>}
                    <p className="text-xs text-muted-foreground">
                        <code>create_response</code> and <code>interrupt_response</code> are managed internally in GA mode. Save changes, then restart AI Engine after active calls finish.
                    </p>
                </div>
            </div>

            <div className="space-y-4">
                <h4 className="font-semibold text-sm border-b pb-2">Audio Configuration</h4>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Input Encoding</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Input Encoding</strong> — codec for audio arriving FROM Asterisk into the engine.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>ulaw</code> — Asterisk-native telephony codec @ 8 kHz (recommended)</li>
                                            <li><code>pcm16</code> / <code>linear16</code> — uncompressed 16-bit PCM, used when Asterisk has already transcoded</li>
                                        </ul>
                                        Must match what your Asterisk dial-plan / AudioSocket actually sends.
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.input_encoding || 'ulaw'}
                            onChange={(e) => handleChange('input_encoding', e.target.value)}
                        >
                            <option value="ulaw">u-law</option>
                            <option value="pcm16">PCM16</option>
                            <option value="linear16">Linear16</option>
                        </select>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Input Sample Rate (Hz)</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Input Sample Rate</strong> — sample rate of audio arriving from Asterisk.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>8000</code> — standard for <code>ulaw</code> / <code>alaw</code> telephony (PSTN, SIP)</li>
                                            <li><code>16000</code> — wideband HD voice (G.722, Opus)</li>
                                            <li><code>24000</code> — only if Asterisk is already upsampling for you</li>
                                        </ul>
                                        Must match the actual stream — wrong rate causes chipmunk / slowed-down audio.
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.input_sample_rate_hz || 8000}
                            onChange={(e) => handleChange('input_sample_rate_hz', parseInt(e.target.value))}
                        />
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Output Encoding</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Output Encoding</strong> — codec OpenAI emits to the engine before any local transcoding.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>GA sessions always request PCM16 at 24 kHz; the engine transcodes downstream.</li>
                                            <li>Legacy Beta values remain editable only when Beta is selected.</li>
                                        </ul>
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={isGaApi ? 'linear16' : (config.output_encoding || 'linear16')}
                            onChange={(e) => handleChange('output_encoding', e.target.value)}
                            disabled={isGaApi}
                        >
                            <option value="linear16">Linear16</option>
                            <option value="pcm16">PCM16</option>
                            <option value="ulaw">u-law</option>
                        </select>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Output Sample Rate (Hz)</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Output Sample Rate</strong> — sample rate of OpenAI's emitted audio.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>GA sessions always use <code>24000</code> Hz PCM16 output.</li>
                                            <li>Legacy Beta values remain editable only when Beta is selected.</li>
                                        </ul>
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={isGaApi ? 24000 : (config.output_sample_rate_hz || 24000)}
                            onChange={(e) => handleChange('output_sample_rate_hz', parseInt(e.target.value))}
                            disabled={isGaApi}
                        />
                        {isGaApi && (
                            <p className="text-xs text-muted-foreground">
                                Fixed by the GA wire contract. Restore audio defaults removes stale legacy output overrides.
                            </p>
                        )}
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Target Encoding</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Target Encoding</strong> — codec the engine sends BACK to Asterisk after any local resample.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>mulaw</code> / <code>ulaw</code> — standard PSTN/SIP (US/Canada)</li>
                                            <li><code>alaw</code> — standard PSTN/SIP (most of EU/world)</li>
                                            <li><code>pcm16</code> / <code>linear16</code> — uncompressed; only if your AudioSocket leg is wideband</li>
                                        </ul>
                                        Must match what Asterisk expects on the return path.
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.target_encoding || 'mulaw'}
                            onChange={(e) => handleChange('target_encoding', e.target.value)}
                        >
                            <option value="mulaw">mu-law</option>
                            <option value="ulaw">u-law (alias)</option>
                            <option value="alaw">A-law</option>
                            <option value="pcm16">PCM16</option>
                            <option value="linear16">Linear16</option>
                        </select>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Target Sample Rate (Hz)</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Target Sample Rate</strong> — sample rate of audio sent back to Asterisk.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>8000</code> — required for <code>ulaw</code> / <code>alaw</code> (standard telephony)</li>
                                            <li><code>16000</code>+ — only for wideband legs (G.722, Opus)</li>
                                        </ul>
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.target_sample_rate_hz || 8000}
                            onChange={(e) => handleChange('target_sample_rate_hz', parseInt(e.target.value))}
                        />
                    </div>
                    <div className="md:col-span-2">
                        <OutputResamplerField
                            value={config.output_resampler}
                            sourceRate={isGaApi ? 24000 : (config.output_sample_rate_hz || 24000)}
                            targetRate={config.target_sample_rate_hz || 8000}
                            onChange={(value) => handleChange('output_resampler', value)}
                        />
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Provider Input Encoding</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Provider Input Encoding</strong> — codec the engine sends INTO OpenAI's WebSocket (after upsampling caller audio).
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>linear16</code> / <code>pcm16</code> — uncompressed 16-bit PCM (recommended)</li>
                                            <li>Independent of the codec Asterisk used — the engine transcodes</li>
                                        </ul>
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.provider_input_encoding || 'linear16'}
                            onChange={(e) => handleChange('provider_input_encoding', e.target.value)}
                        >
                            <option value="linear16">Linear16</option>
                            <option value="pcm16">PCM16</option>
                        </select>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Provider Input Sample Rate (Hz)</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Provider Input Sample Rate</strong> — sample rate the engine uses when sending PCM to OpenAI.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>24000</code> — OpenAI's native rate; engine upsamples 8 kHz telephony for best quality</li>
                                            <li><code>16000</code> — acceptable, smaller payloads</li>
                                        </ul>
                                        Match this to what OpenAI's session config expects for the chosen model.
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.provider_input_sample_rate_hz || 24000}
                            onChange={(e) => handleChange('provider_input_sample_rate_hz', parseInt(e.target.value))}
                        />
                    </div>
                </div>
            </div>

            <div className="space-y-4">
                <h4 className="font-semibold text-sm border-b pb-2">Behavior</h4>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div className="flex items-center space-x-2">
                        <input
                            type="checkbox"
                            id="openai_realtime_egress_pacer_enabled"
                            className="rounded border-input"
                            checked={config.egress_pacer_enabled ?? true}
                            onChange={(e) => handleChange('egress_pacer_enabled', e.target.checked)}
                        />
                        <label htmlFor="openai_realtime_egress_pacer_enabled" className="text-sm font-medium">Egress Pacer</label>
                        <HelpTooltip
                            content={
                                <>
                                    <strong>Egress Pacer</strong> — paces audio frames out to Asterisk at real-time rate instead of bursting.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li><strong>Enabled (recommended)</strong> — smooth playback, avoids RTP jitter / buffer overruns</li>
                                        <li>Disable only for debugging or non-realtime sinks</li>
                                    </ul>
                                </>
                            }
                        />
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Egress Pacer Warmup (ms)</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Egress Pacer Warmup</strong> — initial buffer the pacer fills before it starts emitting audio.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>320</code> ms — default, ~16 frames of 20 ms audio</li>
                                            <li>Higher: more resilience to network jitter, slightly higher first-word latency</li>
                                            <li>Lower: snappier response start, more risk of underrun on a jittery link</li>
                                        </ul>
                                    </>
                                }
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.egress_pacer_warmup_ms || 320}
                            onChange={(e) => handleChange('egress_pacer_warmup_ms', parseInt(e.target.value))}
                        />
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Response Modalities</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Response Modalities</strong> — which output streams the model emits.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>audio</code> — voice only (typical phone agent)</li>
                                            <li><code>audio,text</code> — voice + a streamed text transcript (useful for logging, UI display)</li>
                                            <li><code>text</code> — text only, no TTS (rare for phone use)</li>
                                        </ul>
                                    </>
                                }
                                link="https://platform.openai.com/docs/guides/realtime"
                                linkText="OpenAI Realtime docs"
                            />
                        </div>
                        <select
                            className="w-full p-2 rounded border border-input bg-background"
                            value={responseModalitiesValue}
                            onChange={(e) => handleChange('response_modalities', e.target.value.split(',').map((v) => v.trim()).filter(Boolean))}
                        >
                            <option value="audio">Audio</option>
                            <option value="audio,text">Audio & Text</option>
                            <option value="text">Text</option>
                        </select>
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Greeting</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Greeting</strong> — what the agent says first when the call connects.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Spoken before the caller says anything (no waiting for VAD)</li>
                                            <li>Keep it short — long greetings frustrate repeat callers</li>
                                            <li>Leave empty to let the model improvise its own opening from the system instructions</li>
                                        </ul>
                                    </>
                                }
                            />
                        </div>
                        <input
                            type="text"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.greeting || ''}
                            onChange={(e) => handleChange('greeting', e.target.value)}
                            placeholder="Hello, how can I help you?"
                        />
                    </div>
                    <div className="flex items-center space-x-2">
                        <input
                            type="checkbox"
                            id="openai_realtime_enabled"
                            className="rounded border-input"
                            checked={config.enabled ?? true}
                            onChange={(e) => handleChange('enabled', e.target.checked)}
                        />
                        <label htmlFor="openai_realtime_enabled" className="text-sm font-medium">Enabled</label>
                        <HelpTooltip
                            content={
                                <>
                                    <strong>Enabled</strong> — whether this provider is available for routing.
                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                        <li>Disabled providers stay configured but won't accept calls</li>
                                        <li>Useful for staging credentials before flipping live, or temporary takedowns</li>
                                    </ul>
                                </>
                            }
                        />
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Input Gain Target RMS</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Input Gain Target RMS</strong> — target RMS for inbound PCM audio (linear amplitude, 0–32767).
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>0</code> — AGC disabled, raw audio forwarded</li>
                                            <li>Pair a measured target with Input Gain Max dB; gain starts at unity and adjusts gradually</li>
                                        </ul>
                                        Gain follows a smoothed audio level, with a noise floor and peak headroom limit.
                                    </>
                                }
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.input_gain_target_rms || 0}
                            onChange={(e) => handleChange('input_gain_target_rms', parseFloat(e.target.value))}
                        />
                    </div>
                    <div className="space-y-2">
                        <div className="flex items-center gap-1.5">
                            <label className="text-sm font-medium">Input Gain Max dB</label>
                            <HelpTooltip
                                content={
                                    <>
                                        <strong>Input Gain Max dB</strong> — ceiling on AGC amplification, in decibels.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>0</code> — disabled (AGC off)</li>
                                            <li><code>12</code>–<code>20</code> dB — maximum amplification; use Noise Floor RMS to exclude quiet gaps</li>
                                        </ul>
                                        Pair with Input Gain Target RMS; this is the brake on the gain knob.
                                    </>
                                }
                            />
                        </div>
                        <input
                            type="number"
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.input_gain_max_db || 0}
                            onChange={(e) => handleChange('input_gain_max_db', parseFloat(e.target.value))}
                        />
                    </div>
                    <div className="space-y-2">
                        <label className="text-sm font-medium" htmlFor="input-gain-noise-floor">Input Gain Noise Floor RMS</label>
                        <input
                            id="input-gain-noise-floor"
                            type="number"
                            min={0}
                            max={32767}
                            step={1}
                            className="w-full p-2 rounded border border-input bg-background"
                            value={config.input_gain_noise_floor_rms ?? 200}
                            onChange={(e) => handleChange('input_gain_noise_floor_rms', e.target.value ? parseInt(e.target.value, 10) : 200)}
                        />
                        <p className="text-xs text-muted-foreground">At or below this level, gain returns to unity. Default: 200. Applies only when input gain is enabled. Restart the AI Engine after saving.</p>
                    </div>
                </div>
            </div>
            <ConnectionRecoveryFields config={config} onChange={onChange} />
        </div>
    );
};

export default OpenAIRealtimeProviderForm;
