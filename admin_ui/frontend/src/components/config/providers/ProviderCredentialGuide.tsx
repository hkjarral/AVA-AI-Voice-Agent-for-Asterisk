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
    GOOGLE_APPLICATION_CREDENTIALS: 'Vertex AI', AZURE_SPEECH_KEY: 'Azure Speech',
    FISH_AUDIO_API_KEY: 'Fish Audio', kroko_api_key: 'Kroko Cloud', KROKO_API_KEY: 'Kroko Cloud',
    kokoro_api_key: 'Kokoro API', KOKORO_API_KEY: 'Kokoro API',
}));
const completeProcedures = new Set(['Vertex AI','Azure Speech','Fish Audio','Kroko Cloud','Kokoro API']);

const [introduction, ...parts] = manual.trim().split(/^## /m);
const checked = introduction.split('\n').find(line => line.startsWith('Checked on'));
const sections = new Map(parts.map(part => {
    const end = part.indexOf('\n');
    return [part.slice(0, end), part.slice(end).trim()];
}));

export function ProviderCredentialGuide({field}: {field?:string}) {
    const name = field && names.get(field);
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
