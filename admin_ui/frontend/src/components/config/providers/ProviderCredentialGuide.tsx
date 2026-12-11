import type { ComponentProps } from 'react';
import ReactMarkdown from 'react-markdown';
import { SecretInput } from '../../ui/SecretInput';
import manual from '../../../content/provider-credentials.md?raw';

const names = new Map(Object.entries({
    openai_key: 'OpenAI', OPENAI_API_KEY: 'OpenAI',
    groq_key: 'Groq', GROQ_API_KEY: 'Groq',
    deepgram_key: 'Deepgram', DEEPGRAM_API_KEY: 'Deepgram',
    google_key: 'Google Gemini', GOOGLE_API_KEY: 'Google Gemini',
    elevenlabs_key: 'ElevenLabs', ELEVENLABS_API_KEY: 'ElevenLabs',
    xai_key: 'xAI', XAI_API_KEY: 'xAI',
    DEEPSEEK_API_KEY: 'DeepSeek', TELNYX_API_KEY: 'Telnyx', MINIMAX_API_KEY: 'MiniMax',
    CAMB_API_KEY: 'CAMB AI', LOCAL_WS_AUTH_TOKEN: 'Local AI Server',
    GOOGLE_APPLICATION_CREDENTIALS: 'Vertex AI', AZURE_SPEECH_KEY: 'Azure Speech',
    FISH_AUDIO_API_KEY: 'Fish Audio', kroko_api_key: 'Kroko Cloud', KROKO_API_KEY: 'Kroko Cloud',
    kokoro_api_key: 'Kokoro API', KOKORO_API_KEY: 'Kokoro API',
}));
const issuerByHost = new Map(Object.entries({
    'api.openai.com': 'OpenAI',
    'api.deepseek.com': 'DeepSeek',
    'api.groq.com': 'Groq',
    'api.telnyx.com': 'Telnyx',
    'api.minimax.io': 'MiniMax',
    'generativelanguage.googleapis.com': 'Google Gemini',
    'us-speech.googleapis.com': 'Google Cloud Speech-to-Text',
    'eu-speech.googleapis.com': 'Google Cloud Speech-to-Text',
    'speech.googleapis.com': 'Google Cloud Speech-to-Text',
}));

export function endpointCredentialProcedure(address: unknown, providerType?: string, role?: string) {
    try {
        const url = new URL(String(address));
        if (!['https:', 'wss:'].includes(url.protocol)) return 'your inference endpoint';
        if (providerType?.trim().toLowerCase() === 'openai' && role === 'llm'
            && url.href.replace(/\/+$/, '') === 'https://api.vachana.ai/v1') return 'Gnani';
        return issuerByHost.get(url.host) ?? 'your inference endpoint';
    } catch {
        return 'your inference endpoint';
    }
}

const completeProcedures = new Set(['Vertex AI','Azure Speech','Fish Audio','Kroko Cloud','Kokoro API', 'Google Cloud Speech-to-Text', 'Google Cloud Text-to-Speech', 'CAMB AI', 'Local AI Server', 'your inference endpoint']);

const [introduction, ...parts] = manual.trim().split(/^## /m);
const checked = introduction.split('\n').find(line => line.startsWith('Checked on'));
const sections = new Map(parts.map(part => {
    const end = part.indexOf('\n');
    return [part.slice(0, end), part.slice(end).trim()];
}));

export function ProviderCredentialGuide({field, procedure}: {field?:string; procedure?:string}) {
    const name = procedure ?? (field && names.get(field));
    if (!name) return null;
    return <details className="mt-2 text-sm">
        <summary className="cursor-pointer font-medium">Set up {name} credentials</summary>
        <div className="mt-2 space-y-3 [&_ol]:list-decimal [&_ol]:pl-6">
            <p>{checked}</p>
            <ReactMarkdown>{sections.get(name)}</ReactMarkdown>
            {!completeProcedures.has(name) && <ReactMarkdown>{sections.get('Save and verify in AVA')}</ReactMarkdown>}
        </div>
    </details>;
}

export function ProviderSecretInput(props: ComponentProps<typeof SecretInput>) {
    if (!names.has(props.name)) return <SecretInput {...props}/>;
    return <div className="min-w-0 flex-1">
        <SecretInput {...props}/>
        <ProviderCredentialGuide field={props.name}/>
    </div>;
}
