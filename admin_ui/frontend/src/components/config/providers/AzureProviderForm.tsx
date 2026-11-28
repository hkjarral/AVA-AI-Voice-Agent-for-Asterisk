import {ProviderFormSection} from './ProviderSettingsSections';
import { ProviderCredentialGuide } from './ProviderCredentialGuide';
import { Field, Select, TextInput, Toggle } from '@/components/ui';
import React from 'react';
import { ExternalLink, Info } from 'lucide-react';
import OutputResamplerField from './OutputResamplerField';

interface AzureProviderFormProps {
    config: any;
    onChange: (newConfig: any) => void;
}

const AZURE_OUTPUT_FORMATS = [
    { value: 'riff-8khz-16bit-mono-pcm', label: 'RIFF 8 kHz 16-bit PCM (recommended for telephony)' },
    { value: 'riff-16khz-16bit-mono-pcm', label: 'RIFF 16 kHz 16-bit PCM' },
    { value: 'riff-24khz-16bit-mono-pcm', label: 'RIFF 24 kHz 16-bit PCM' },
    { value: 'raw-8khz-8bit-mono-mulaw', label: 'Raw 8 kHz 8-bit μ-law' },
    { value: 'raw-8khz-8bit-mono-alaw', label: 'Raw 8 kHz 8-bit A-law' },
    { value: 'raw-8khz-16bit-mono-pcm', label: 'Raw 8 kHz 16-bit PCM' },
    { value: 'raw-16khz-16bit-mono-pcm', label: 'Raw 16 kHz 16-bit PCM' },
    { value: 'audio-24khz-160kbitrate-mono-mp3', label: 'MP3 24 kHz 160 kbps' },
];

const AZURE_COMMON_REGIONS = [
    'eastus', 'eastus2', 'westus', 'westus2', 'westus3',
    'centralus', 'northcentralus', 'southcentralus',
    'northeurope', 'westeurope',
    'uksouth', 'francecentral', 'germanywestcentral',
    'eastasia', 'southeastasia', 'japaneast', 'koreacentral',
    'australiaeast', 'brazilsouth', 'canadacentral',
];

const AzureProviderForm: React.FC<AzureProviderFormProps> = ({ config, onChange }) => {
    const handleChange = (field: string, value: any) => {
        onChange({ ...config, [field]: value });
    };

    // Determine mode from capabilities
    const caps: string[] = Array.isArray(config.capabilities) ? config.capabilities : [];
    const isStt = caps.includes('stt');
    const isTts = caps.includes('tts');

    const variant = config.variant || 'realtime';

    return (
        <div className="space-y-6">

            {/* Info Banner */}
            <ProviderFormSection tab="connection"><ProviderCredentialGuide field="AZURE_SPEECH_KEY"/></ProviderFormSection>
            <ProviderFormSection tab="models"><div className="bg-blue-50/50 dark:bg-blue-900/10 p-4 rounded-md border border-blue-100 dark:border-blue-900/20">
                <div className="flex items-start gap-3">
                    <Info className="w-5 h-5 text-blue-600 dark:text-blue-400 mt-0.5 flex-shrink-0" />
                    <div className="text-sm text-blue-800 dark:text-blue-300">
                        <p className="font-semibold mb-1">Microsoft Azure Speech Service</p>
                        <p className="text-blue-700 dark:text-blue-400">
                            Modular STT and TTS via Azure Cognitive Services REST API.
                            Configure your resource region and set <code className="bg-blue-100 dark:bg-blue-900/50 px-1 rounded">AZURE_SPEECH_KEY</code> in your environment.
                        </p>
                        <a
                            href="https://portal.azure.com/#create/Microsoft.CognitiveServicesSpeechServices"
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-blue-600 dark:text-blue-400 hover:underline mt-1 text-xs"
                        >
                            <ExternalLink className="w-3 h-3" /> Create Azure Speech Resource
                        </a>
                    </div>
                </div>
            </div></ProviderFormSection>

            {/* Authentication */}
            <ProviderFormSection tab="connection"><div>
                <h4 className="font-semibold mb-3">Authentication</h4>
                <div className="bg-amber-50/30 dark:bg-amber-900/10 p-3 rounded-md border border-amber-200 dark:border-amber-900/30 mb-3">
                    <p className="text-sm text-amber-800 dark:text-amber-300">
                        <strong>⚠️ Required:</strong> Set <code className="bg-amber-100 dark:bg-amber-900/50 px-1 rounded">AZURE_SPEECH_KEY</code> in your <strong>.env file</strong>.
                        Never put your API key directly in YAML.
                    </p>
                </div>
            </div></ProviderFormSection>

            {/* Region */}
            <ProviderFormSection tab="connection"><div className="space-y-2">
                <div className="flex items-center gap-1.5">
                    <Field className="text-sm font-medium" label={<>Azure Region <span className="text-destructive ml-1">*</span></>} help={
                            <>
                                <strong>Azure Region</strong> — the Azure region your Speech resource is deployed in.
                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                    <li>Common: <code>eastus</code>, <code>westus2</code>, <code>westeurope</code></li>
                                    <li>Pick the region nearest your AI engine for lowest latency</li>
                                    <li>Must match the region of the resource that owns your <code>AZURE_SPEECH_KEY</code></li>
                                </ul>
                            </>
                        } helpLink="https://learn.microsoft.com/en-us/azure/ai-services/speech-service/regions" helpLinkText="Azure regions"><span/></Field>

                </div>
                <div className="flex gap-2">
                    <Select
                        className="flex-1"
                        aria-label="Azure region preset"
                        value={AZURE_COMMON_REGIONS.includes(config.region || 'eastus') ? (config.region || 'eastus') : '__custom__'}
                        onChange={(e) => {
                            if (e.target.value !== '__custom__') {
                                handleChange('region', e.target.value);
                            }
                        }}
                    >
                        {AZURE_COMMON_REGIONS.map(r => (
                            <option key={r} value={r}>{r}</option>
                        ))}
                        <option value="__custom__">Custom...</option>
                    </Select>
                    <TextInput
                        type="text"
                        className="flex-1 font-mono"
                        value={config.region || 'eastus'}
                        onChange={(e) => handleChange('region', e.target.value)}
                        aria-label="Azure region"
                        placeholder="eastus"
                    />
                </div>
                <p className="text-xs text-muted-foreground">
                    The region your Azure Speech resource is deployed in. Both the dropdown and text field are synced — use whichever is convenient.
                </p>
            </div></ProviderFormSection>

            {/* STT-specific settings */}
            {isStt && (
                <div>
                    <ProviderFormSection tab="models"><h4 className="font-semibold mb-3">Speech-to-Text Settings</h4></ProviderFormSection>
                    <div className="space-y-4">

                        {/* STT Variant */}
                        <div className="space-y-2">
                            <ProviderFormSection tab="connection"><div className="flex items-center gap-1.5">
                                <Field className="text-sm font-medium" label={<>Recognition Variant</>} help={
                                        <>
                                            <strong>Recognition Variant</strong> — pick how Azure transcribes audio.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><strong>Real-Time</strong>: low-latency streaming over WebSocket. Best for live calls.</li>
                                                <li><strong>Fast Transcription</strong>: batched REST endpoint with higher accuracy. Best for short, non-interactive utterances.</li>
                                            </ul>
                                            Pricing: realtime ~$1/hour.
                                        </>
                                    } helpLink="https://learn.microsoft.com/en-us/azure/ai-services/speech-service/fast-transcription-create" helpLinkText="Fast vs Real-Time"><span/></Field>

                            </div></ProviderFormSection>
                            <ProviderFormSection tab="models"><div className="flex gap-3">
                                <Field className="flex items-center gap-2 border p-3 rounded-lg cursor-pointer hover:bg-accent has-[:checked]:bg-accent has-[:checked]:border-primary flex-1" label="Real-Time" help="Stream speech continuously through Azure Speech SDK for low latency recognition."><TextInput
                                        type="radio"
                                        name="azure_stt_variant"
                                        value="realtime"
                                        checked={variant === 'realtime'}
                                        onChange={() => handleChange('variant', 'realtime')}
                                        className="w-4 h-4"
                                    /><div>

                                        <span className="block text-xs text-muted-foreground">Low-latency continuous Speech SDK stream</span>
                                    </div></Field>
                                <Field className="flex items-center gap-2 border p-3 rounded-lg cursor-pointer hover:bg-accent has-[:checked]:bg-accent has-[:checked]:border-primary flex-1" label="Fast Transcription" help="Send recorded audio using Azure Fast Transcription multipart uploads."><TextInput
                                        type="radio"
                                        name="azure_stt_variant"
                                        value="fast"
                                        checked={variant === 'fast'}
                                        onChange={() => handleChange('variant', 'fast')}
                                        className="w-4 h-4"
                                    /><div>

                                        <span className="block text-xs text-muted-foreground">Higher accuracy, multipart upload</span>
                                    </div></Field>
                            </div></ProviderFormSection>
                            <ProviderFormSection tab="models"><p className="text-xs text-muted-foreground">
                                The <code>azure_stt</code> pipeline alias will route to <code>azure_stt_{variant}</code>.
                                You can also directly reference <code>azure_stt_fast</code> or <code>azure_stt_realtime</code> in pipelines.
                            </p></ProviderFormSection>
                        </div>

                        {/* Language */}
                        <ProviderFormSection tab="models"><div className="space-y-2">
                            <Field
                                label="Recognition Language"
                                help={
                                    <>
                                        <strong>Recognition Language</strong> — the BCP-47 locale of the speech Azure should expect.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>e.g. <code>en-US</code>, <code>es-ES</code>, <code>fr-FR</code>, <code>de-DE</code></li>
                                            <li>100+ languages supported; pass a comma-separated list for auto-detect</li>
                                            <li>Wrong locale hurts accuracy more than any other knob</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/language-support?tabs=stt"
                                helpLinkText="STT language support"
                            >
                                <TextInput
                                    type="text"
                                    value={config.language || 'en-US'}
                                    onChange={(e) => handleChange('language', e.target.value)}
                                    placeholder="en-US"
                                />
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                BCP-47 locale code (e.g., <code>en-US</code>, <code>es-ES</code>, <code>fr-FR</code>).{' '}
                                <a
                                    href="https://learn.microsoft.com/azure/ai-services/speech-service/language-support?tabs=stt"
                                    target="_blank" rel="noopener noreferrer"
                                    className="text-primary underline"
                                >
                                    Supported languages
                                </a>
                            </p>
                        </div></ProviderFormSection>

                        {/* Advanced: Custom endpoints */}
                        <details className="border border-border rounded-md">
                            <ProviderFormSection tab="models"><summary className="p-3 text-sm font-medium cursor-pointer hover:bg-accent">Advanced: Custom Endpoints</summary></ProviderFormSection>
                            <div className="p-3 space-y-3 border-t border-border">
                                <ProviderFormSection tab="connection"><div className="space-y-2">
                                    <Field
                                        label="Real-Time STT Endpoint URL (optional)"
                                        help={
                                            <>
                                                <strong>Real-Time STT Endpoint</strong> — override the auto-generated streaming URL.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default is <code>https://&lt;region&gt;.stt.speech.microsoft.com/…</code></li>
                                                    <li>Set this only for sovereign clouds, private endpoints, or custom-domain Speech resources</li>
                                                    <li>Leave empty for normal Azure public cloud</li>
                                                </ul>
                                            </>
                                        }
                                        helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/sovereign-clouds"
                                        helpLinkText="Sovereign clouds"
                                    >
                                        <TextInput
                                            type="text"
                                            className="font-mono"
                                            value={config.realtime_stt_base_url || ''}
                                            onChange={(e) => handleChange('realtime_stt_base_url', e.target.value || null)}
                                            placeholder={`https://${config.region || 'eastus'}.stt.speech.microsoft.com/...`}
                                        />
                                    </Field>
                                    <p className="text-xs text-muted-foreground">Leave empty to auto-generate from region.</p>
                                </div></ProviderFormSection>
                                <ProviderFormSection tab="connection"><Field
                                    label="Fast Transcription Endpoint URL (optional)"
                                    help={
                                        <>
                                            <strong>Fast Transcription Endpoint</strong> — override the auto-generated batch URL.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>Default is <code>https://&lt;region&gt;.api.cognitive.microsoft.com/…</code></li>
                                                <li>Only set this for sovereign clouds or private endpoints</li>
                                            </ul>
                                        </>
                                    }
                                    helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/fast-transcription-create"
                                    helpLinkText="Fast Transcription"
                                    className="space-y-2"
                                >
                                    <TextInput
                                        type="text"
                                        className="font-mono"
                                        value={config.fast_stt_base_url || ''}
                                        onChange={(e) => handleChange('fast_stt_base_url', e.target.value || null)}
                                        placeholder={`https://${config.region || 'eastus'}.api.cognitive.microsoft.com/...`}
                                    />
                                </Field></ProviderFormSection>
                                <ProviderFormSection tab="connection"><div className="space-y-2">
                                    <Field
                                        label="Fast Transcription API Version (optional)"
                                        help={
                                            <>
                                                <strong>Fast Transcription API Version</strong> — the <code>api-version</code> query string sent to the batch endpoint.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Format: <code>YYYY-MM-DD</code> (e.g. <code>2024-11-15</code>)</li>
                                                    <li>Leave empty to use the engine's default pinned version</li>
                                                </ul>
                                            </>
                                        }
                                        helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/fast-transcription-create"
                                        helpLinkText="API versions"
                                    >
                                        <TextInput
                                            type="text"
                                            className="font-mono"
                                            value={config.api_version || ''}
                                            onChange={(e) => handleChange('api_version', e.target.value || null)}
                                            placeholder="2024-11-15"
                                        />
                                    </Field>
                                    <p className="text-xs text-muted-foreground">The API version for the fast transcription endpoint.</p>
                                </div></ProviderFormSection>
                                <ProviderFormSection tab="advanced"><div className="space-y-2">
                                    <Field
                                        label="Real-Time VAD End Silence Timeout (ms)"
                                        help={
                                            <>
                                                <strong>VAD End Silence Timeout</strong> — how long Azure waits after speech stops before finalizing a recognition.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default <code>300ms</code> — short because Asterisk handles primary TalkDetect</li>
                                                    <li>Increase if Azure cuts off slow speakers mid-thought</li>
                                                    <li>Decrease for snappier turn-taking</li>
                                                </ul>
                                            </>
                                        }
                                        helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/how-to-recognize-speech"
                                        helpLinkText="Recognition settings"
                                    >
                                        <TextInput
                                            type="number"
                                            min="50"
                                            step="50"
                                            value={config.vad_silence_timeout_ms ?? 300}
                                            onChange={(e) => handleChange('vad_silence_timeout_ms', parseInt(e.target.value))}
                                        />
                                    </Field>
                                    <p className="text-xs text-muted-foreground">Azure SDK end silence timeout. Default is 300ms since Asterisk handles primary TalkDetect.</p>
                                </div></ProviderFormSection>
                                <ProviderFormSection tab="advanced"><div className="space-y-2">
                                    <Field
                                        label="Real-Time VAD Initial Silence Timeout (ms)"
                                        help={
                                            <>
                                                <strong>VAD Initial Silence Timeout</strong> — how long Azure waits for the caller to start speaking before giving up.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default <code>5000ms</code> (5 seconds)</li>
                                                    <li>Raise for hesitant or elderly callers</li>
                                                    <li>Lower to detect dead air faster</li>
                                                </ul>
                                            </>
                                        }
                                        helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/how-to-recognize-speech"
                                        helpLinkText="Recognition settings"
                                    >
                                        <TextInput
                                            type="number"
                                            min="1000"
                                            step="500"
                                            value={config.vad_initial_silence_timeout_ms ?? 5000}
                                            onChange={(e) => handleChange('vad_initial_silence_timeout_ms', parseInt(e.target.value))}
                                        />
                                    </Field>
                                    <p className="text-xs text-muted-foreground">How long Azure waits for speech to begin before stopping. Default is 5000ms.</p>
                                </div></ProviderFormSection>
                                <ProviderFormSection tab="advanced"><Field
                                    label="Request Timeout (seconds)"
                                    help={
                                        <>
                                            <strong>Request Timeout</strong> — max time the engine waits for Azure's STT response before failing the request.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li>Default <code>15s</code></li>
                                                <li>Affects HTTP/REST calls — streaming has its own VAD-based finalization</li>
                                            </ul>
                                        </>
                                    }
                                    className="space-y-2"
                                >
                                    <TextInput
                                        type="number"
                                        step="0.5"
                                        min="1"
                                        value={config.request_timeout_sec ?? 15.0}
                                        onChange={(e) => handleChange('request_timeout_sec', parseFloat(e.target.value))}
                                    />
                                </Field></ProviderFormSection>
                            </div>
                        </details>
                    </div>
                </div>
            )}

            {/* TTS-specific settings */}
            {isTts && (
                <div>
                    <ProviderFormSection tab="models"><h4 className="font-semibold mb-3">Text-to-Speech Settings</h4></ProviderFormSection>
                    <div className="space-y-4">

                        {/* Voice Name */}
                        <ProviderFormSection tab="models"><div className="space-y-2">
                            <Field
                                label={<>Neural Voice Name <span className="text-destructive ml-1">*</span></>}
                                help={
                                    <>
                                        <strong>Neural Voice Name</strong> — which Azure neural voice synthesizes the response.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Format: <code>&lt;locale&gt;-&lt;Name&gt;Neural</code> — e.g. <code>en-US-JennyNeural</code>, <code>en-US-AriaNeural</code></li>
                                            <li>400+ voices across 140+ languages</li>
                                            <li>Multilingual voices end in <code>MultilingualNeural</code> and obey the lang tag below</li>
                                            <li>Pricing: ~$16 per 1M characters (Neural)</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/language-support?tabs=tts"
                                helpLinkText="Voice gallery"
                            >
                                <TextInput
                                    type="text"
                                    value={config.voice_name || 'en-US-JennyNeural'}
                                    onChange={(e) => handleChange('voice_name', e.target.value)}
                                    placeholder="en-US-JennyNeural"
                                />
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                Full Azure neural voice name.{' '}
                                <a
                                    href="https://learn.microsoft.com/azure/ai-services/speech-service/language-support?tabs=tts"
                                    target="_blank" rel="noopener noreferrer"
                                    className="text-primary underline"
                                >
                                    Browse voice gallery
                                </a>
                                {' '}— e.g., <code>es-ES-AlvaroNeural</code>, <code>fr-FR-DeniseNeural</code>.
                            </p>
                        </div></ProviderFormSection>

                        {/* Base language (xml:lang on <speak>) */}
                        <ProviderFormSection tab="models"><div className="space-y-2">
                            <Field
                                label={<>Base Language <span className="text-muted-foreground text-xs font-normal">(optional)</span></>}
                                help={
                                    <>
                                        <strong>Base Language</strong> — the BCP-47 locale set on the SSML <code>&lt;speak xml:lang="…"&gt;</code> root element.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Leave empty to derive from voice name (e.g. <code>en-US-JennyNeural</code> → <code>en-US</code>)</li>
                                            <li>Override when SSML pronunciation differs from voice locale</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/speech-synthesis-markup-structure"
                                helpLinkText="SSML structure"
                            >
                                <TextInput
                                    type="text"
                                    value={config.language || ''}
                                    onChange={(e) => handleChange('language', e.target.value || null)}
                                    placeholder="Auto (derived from voice name, e.g. en-US)"
                                />
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                BCP-47 locale for the SSML <code>xml:lang</code> attribute on <code>&lt;speak&gt;</code>.
                                Leave empty to auto-derive from the voice name (e.g. <code>zh-CN-XiaochenMultilingualNeural</code> → <code>zh-CN</code>).
                            </p>
                        </div></ProviderFormSection>

                        {/* Multilingual lang tag (<lang xml:lang="...">) */}
                        <ProviderFormSection tab="models"><div className="space-y-2">
                            <Field
                                label={<>Multilingual Target Language <span className="text-muted-foreground text-xs font-normal">(optional)</span></>}
                                help={
                                    <>
                                        <strong>Multilingual Target Language</strong> — wraps speech in <code>&lt;lang xml:lang="…"&gt;</code> to switch language mid-utterance.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li>Only works with <code>*MultilingualNeural</code> voices</li>
                                            <li>Example: voice <code>zh-CN-XiaochenMultilingualNeural</code> + tag <code>es-MX</code> speaks Spanish</li>
                                            <li>Leave empty for monolingual voices</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/speech-synthesis-markup-voice#multilingual-voices"
                                helpLinkText="Multilingual voices"
                            >
                                <TextInput
                                    type="text"
                                    value={config.lang_tag || ''}
                                    onChange={(e) => handleChange('lang_tag', e.target.value || null)}
                                    placeholder="e.g. es-MX, en-US, fr-FR"
                                />
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                For multilingual neural voices. When set, the text is wrapped in{' '}
                                <code>&lt;lang xml:lang="…"&gt;</code> inside the SSML, telling Azure which language to speak —
                                even if the voice's native locale is different.
                                Example: voice <code>zh-CN-XiaochenMultilingualNeural</code> + lang tag <code>es-MX</code>{' '}
                                will speak Spanish with a multilingual Chinese voice.{' '}
                                <a
                                    href="https://learn.microsoft.com/azure/ai-services/speech-service/speech-synthesis-markup-voice#multilingual-voices"
                                    target="_blank" rel="noopener noreferrer"
                                    className="text-primary underline"
                                >
                                    Learn more
                                </a>
                            </p>
                        </div></ProviderFormSection>

                        {/* Output Format */}
                        <ProviderFormSection tab="audio"><div className="space-y-2">
                            <Field
                                label="Output Audio Format"
                                help={
                                    <>
                                        <strong>Output Audio Format</strong> — the raw format Azure returns from synthesis. The engine then decodes and resamples to Target Encoding.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>riff-8khz-16bit-mono-pcm</code> — recommended for telephony</li>
                                            <li><code>raw-8khz-8bit-mono-mulaw</code> — direct μ-law, skip resample</li>
                                            <li><code>audio-24khz-160kbitrate-mono-mp3</code> — compressed, useful for archival</li>
                                        </ul>
                                    </>
                                }
                                helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/rest-text-to-speech#audio-outputs"
                                helpLinkText="Output formats"
                            >
                                <Select
                                    value={config.output_format || 'raw-8khz-16bit-mono-pcm'}
                                    onChange={(e) => handleChange('output_format', e.target.value)}
                                >
                                    {AZURE_OUTPUT_FORMATS.map(f => (
                                        <option key={f.value} value={f.value}>{f.label}</option>
                                    ))}
                                </Select>
                            </Field>
                            <p className="text-xs text-muted-foreground">
                                This is the format Azure returns. The engine will decode and resample to the target encoding below.
                            </p>
                        </div></ProviderFormSection>

                        {/* Target Encoding + Sample Rate */}
                        <ProviderFormSection tab="audio"><div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                            <div className="space-y-2">
                                <Field
                                    label="Target Encoding"
                                    help={
                                        <>
                                            <strong>Target Encoding</strong> — codec the engine resamples synthesized audio into before handing it to Asterisk.
                                            <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                <li><code>mulaw</code> — telephony standard (ulaw)</li>
                                                <li><code>pcm</code> — PCM 16-bit LE</li>
                                                <li><code>slin16</code> — Asterisk SLIN 16 kHz</li>
                                            </ul>
                                            Must match the codec your Asterisk channel uses.
                                        </>
                                    }
                                >
                                    <Select
                                        value={config.target_encoding || 'mulaw'}
                                        onChange={(e) => handleChange('target_encoding', e.target.value)}
                                    >
                                        <option value="mulaw">μ-law (mulaw) — telephony standard</option>
                                        <option value="pcm">PCM 16-bit LE</option>
                                        <option value="slin16">SLIN 16 kHz</option>
                                    </Select>
                                </Field>
                                <p className="text-xs text-muted-foreground">Encoding the Asterisk channel expects.</p>
                            </div>
                            <Field
                                label="Target Sample Rate (Hz)"
                                help={
                                    <>
                                        <strong>Target Sample Rate</strong> — output sample rate after resampling.
                                        <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                            <li><code>8000 Hz</code> — telephony / PSTN</li>
                                            <li><code>16000 Hz</code> — wideband / HD voice</li>
                                            <li><code>24000 Hz</code> — neural-native; best fidelity</li>
                                        </ul>
                                        Use 8 kHz for SIP/PSTN unless you've configured wideband codecs.
                                    </>
                                }
                                className="space-y-2"
                            >
                                <Select
                                    value={config.target_sample_rate_hz ?? 8000}
                                    onChange={(e) => handleChange('target_sample_rate_hz', parseInt(e.target.value))}
                                >
                                    <option value={8000}>8000 Hz (telephony)</option>
                                    <option value={16000}>16000 Hz</option>
                                    <option value={22050}>22050 Hz</option>
                                    <option value={24000}>24000 Hz</option>
                                </Select>
                            </Field>
                        </div></ProviderFormSection>
                        <ProviderFormSection tab="models"><OutputResamplerField
                            value={config.output_resampler}
                            sourceRate={Number((config.output_format || '').match(/(8|16|24)khz/i)?.[1] || 8) * 1000}
                            targetRate={config.target_sample_rate_hz || 8000}
                            onChange={(value) => handleChange('output_resampler', value)}
                        /></ProviderFormSection>

                        {/* Streaming */}
                        <ProviderFormSection tab="models"><div className="flex items-start gap-3 p-3 border rounded-md">
                            <Toggle
                                role="checkbox"
                                id="azure_tts_streaming"
                                className="mt-0.5"
                                checked={config.streaming !== false}
                                onChange={(e) => handleChange('streaming', e.target.checked)}
                            />
                            <div>
                                <Field htmlFor="azure_tts_streaming" className="text-sm font-medium cursor-pointer" label={<>Streaming (chunked response)</>} help="Receive synthesized audio in chunks to begin playback before the full response completes."><span/></Field>
                                <p className="text-xs text-muted-foreground mt-0.5">
                                    Yield audio chunks as they arrive instead of waiting for the full synthesis.
                                    Significantly reduces time-to-first-audio.{' '}
                                    <a
                                        href="https://learn.microsoft.com/azure/ai-services/speech-service/how-to-lower-speech-synthesis-latency"
                                        target="_blank" rel="noopener noreferrer"
                                        className="text-primary underline"
                                    >
                                        Learn more
                                    </a>
                                </p>
                            </div>
                        </div></ProviderFormSection>

                        {/* Prosody (SSML) */}
                        <ProviderFormSection tab="models"><details className="border border-border rounded-md">
                            <summary className="p-3 text-sm font-medium cursor-pointer hover:bg-accent">Voice Prosody (pitch &amp; rate)</summary>
                            <div className="p-3 space-y-3 border-t border-border">
                                <p className="text-xs text-muted-foreground">
                                    Controls injected into the SSML <code>&lt;prosody&gt;</code> tag.
                                    Leave blank to use the voice's default.
                                    Use <a href="https://learn.microsoft.com/azure/ai-services/speech-service/speech-synthesis-markup-voice#adjust-prosody" target="_blank" rel="noopener noreferrer" className="text-primary underline">Azure SSML prosody syntax</a>.
                                </p>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <div className="space-y-2">
                                        <Field
                                            label="Pitch"
                                            help={
                                                <>
                                                    <strong>Pitch</strong> — SSML <code>&lt;prosody pitch="…"&gt;</code> value.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Named: <code>x-low</code>, <code>low</code>, <code>medium</code>, <code>high</code>, <code>x-high</code></li>
                                                        <li>Relative: <code>+10%</code>, <code>-5%</code>, <code>+50Hz</code></li>
                                                        <li>Empty = voice default</li>
                                                    </ul>
                                                </>
                                            }
                                            helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/speech-synthesis-markup-voice#adjust-prosody"
                                            helpLinkText="Prosody syntax"
                                        >
                                            <Select
                                                value={['x-low', 'low', 'medium', 'high', 'x-high', 'default'].includes(config.prosody_pitch || '') ? (config.prosody_pitch || '') : '__custom__'}
                                                onChange={(e) => {
                                                    if (e.target.value !== '__custom__') handleChange('prosody_pitch', e.target.value || null);
                                                }}
                                            >
                                                <option value="">Default (voice default)</option>
                                                <option value="x-low">x-low</option>
                                                <option value="low">low</option>
                                                <option value="medium">medium</option>
                                                <option value="high">high</option>
                                                <option value="x-high">x-high</option>
                                                <option value="__custom__">Custom value...</option>
                                            </Select>
                                        </Field>
                                        <TextInput
                                            type="text"
                                            className="font-mono"
                                            value={config.prosody_pitch || ''}
                                            onChange={(e) => handleChange('prosody_pitch', e.target.value || null)}
                                            placeholder="e.g. +10%, -5%, high"
                                        />
                                    </div>
                                    <div className="space-y-2">
                                        <Field
                                            label="Speaking Rate"
                                            help={
                                                <>
                                                    <strong>Speaking Rate</strong> — SSML <code>&lt;prosody rate="…"&gt;</code> value.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Named: <code>x-slow</code>, <code>slow</code>, <code>medium</code>, <code>fast</code>, <code>x-fast</code></li>
                                                        <li>Relative: <code>+20%</code>, <code>0.8</code> (multiplier), <code>-10%</code></li>
                                                        <li>Empty = voice default (~1.0×)</li>
                                                    </ul>
                                                </>
                                            }
                                            helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/speech-synthesis-markup-voice#adjust-prosody"
                                            helpLinkText="Prosody syntax"
                                        >
                                            <Select
                                                value={['x-slow', 'slow', 'medium', 'fast', 'x-fast', 'default'].includes(config.prosody_rate || '') ? (config.prosody_rate || '') : '__custom__'}
                                                onChange={(e) => {
                                                    if (e.target.value !== '__custom__') handleChange('prosody_rate', e.target.value || null);
                                                }}
                                            >
                                                <option value="">Default (voice default)</option>
                                                <option value="x-slow">x-slow</option>
                                                <option value="slow">slow</option>
                                                <option value="medium">medium</option>
                                                <option value="fast">fast</option>
                                                <option value="x-fast">x-fast</option>
                                                <option value="__custom__">Custom value...</option>
                                            </Select>
                                        </Field>
                                        <TextInput
                                            type="text"
                                            className="font-mono"
                                            value={config.prosody_rate || ''}
                                            onChange={(e) => handleChange('prosody_rate', e.target.value || null)}
                                            placeholder="e.g. +20%, 0.8, slow"
                                        />
                                    </div>
                                </div>
                            </div>
                        </details></ProviderFormSection>

                        {/* Advanced: Chunk + Timeout + Custom URL */}
                        <details className="border border-border rounded-md">
                            <ProviderFormSection tab="models"><summary className="p-3 text-sm font-medium cursor-pointer hover:bg-accent">Advanced: Streaming &amp; Timeouts</summary></ProviderFormSection>
                            <div className="p-3 space-y-3 border-t border-border">
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <ProviderFormSection tab="audio"><div className="space-y-2">
                                        <Field
                                            label="Chunk Size (ms)"
                                            help={
                                                <>
                                                    <strong>Chunk Size</strong> — audio chunk duration the engine emits per frame.
                                                    <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                        <li>Default <code>20ms</code> — standard for SIP/RTP telephony</li>
                                                        <li>Larger chunks reduce per-frame overhead but increase jitter risk</li>
                                                    </ul>
                                                </>
                                            }
                                        >
                                            <TextInput
                                                type="number"
                                                min="10"
                                                max="200"
                                                value={config.chunk_size_ms ?? 20}
                                                onChange={(e) => handleChange('chunk_size_ms', parseInt(e.target.value))}
                                            />
                                        </Field>
                                        <p className="text-xs text-muted-foreground">
                                            Audio chunk size yielded per frame. 20ms is the standard for telephony.
                                        </p>
                                    </div></ProviderFormSection>
                                    <ProviderFormSection tab="advanced"><Field
                                        label="Request Timeout (seconds)"
                                        help={
                                            <>
                                                <strong>Request Timeout</strong> — max wait for Azure TTS HTTP response before failing.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default <code>15s</code></li>
                                                    <li>Increase for very long SSML payloads or slow regions</li>
                                                </ul>
                                            </>
                                        }
                                        className="space-y-2"
                                    >
                                        <TextInput
                                            type="number"
                                            step="0.5"
                                            min="1"
                                            value={config.request_timeout_sec ?? 15.0}
                                            onChange={(e) => handleChange('request_timeout_sec', parseFloat(e.target.value))}
                                        />
                                    </Field></ProviderFormSection>
                                </div>
                                <ProviderFormSection tab="connection"><div className="space-y-2">
                                    <Field
                                        label="Custom TTS Endpoint URL (optional)"
                                        help={
                                            <>
                                                <strong>Custom TTS Endpoint</strong> — override the auto-generated synthesis URL.
                                                <ul className="list-disc pl-4 mt-1 space-y-0.5">
                                                    <li>Default: <code>https://&lt;region&gt;.tts.speech.microsoft.com/cognitiveservices/v1</code></li>
                                                    <li>Set for sovereign clouds, private endpoints, or custom-domain Speech resources</li>
                                                </ul>
                                            </>
                                        }
                                        helpLink="https://learn.microsoft.com/azure/ai-services/speech-service/sovereign-clouds"
                                        helpLinkText="Sovereign clouds"
                                    >
                                        <TextInput
                                            type="text"
                                            className="font-mono"
                                            value={config.tts_base_url || ''}
                                            onChange={(e) => handleChange('tts_base_url', e.target.value || null)}
                                            placeholder={`https://${config.region || 'eastus'}.tts.speech.microsoft.com/cognitiveservices/v1`}
                                        />
                                    </Field>
                                    <p className="text-xs text-muted-foreground">Leave empty to auto-generate from region.</p>
                                </div></ProviderFormSection>
                            </div>
                        </details>
                    </div>
                </div>
            )}

            {/* Enabled toggle */}
            <ProviderFormSection tab="connection"><div className="flex items-center space-x-2 pt-2">
                <Toggle
                    role="checkbox"
                    id="azure_enabled"
                    checked={config.enabled ?? true}
                    onChange={(e) => handleChange('enabled', e.target.checked)}
                />
                <Field htmlFor="azure_enabled" className="text-sm font-medium" label={<>Enabled</>} help="Enable this provider for new calls. Existing calls continue with their current settings."><span/></Field>
            </div></ProviderFormSection>
        </div>
    );
};

export default AzureProviderForm;
