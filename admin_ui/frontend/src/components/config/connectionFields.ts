import {hasEnvValue,type EnvValue} from '../../utils/envValue';
export const ariFields: Record<string,string> = {
    ASTERISK_HOST: 'Asterisk Host',
    ASTERISK_ARI_PORT: 'ARI Port',
    ASTERISK_ARI_USERNAME: 'ARI Username',
    ASTERISK_ARI_PASSWORD: 'ARI Password',
};

export const ariAliases: Record<string,string> = {ASTERISK_ARI_USERNAME:'ARI_USERNAME', ASTERISK_ARI_PASSWORD:'ARI_PASSWORD'};
export function ariStorageKey(key:string, values:Record<string,EnvValue>):string {
    const alias=ariAliases[key];
    if (alias && !hasEnvValue(values[key]) && hasEnvValue(values[alias])) return alias;
    return key;
}

const sharedKeys: Record<string,string> = {
    OPENAI_API_KEY:'OpenAI API Key', GROQ_API_KEY:'Groq API Key', DEEPGRAM_API_KEY:'Deepgram API Key',
    GOOGLE_API_KEY:'Google API Key', TELNYX_API_KEY:'Telnyx API Key', ELEVENLABS_API_KEY:'ElevenLabs API Key',
    XAI_API_KEY:'xAI API Key', DEEPSEEK_API_KEY:'DeepSeek API Key', CAMB_API_KEY:'CAMB API Key',
    FISH_AUDIO_API_KEY:'Fish Audio API Key', MINIMAX_API_KEY:'MiniMax API Key', KROKO_API_KEY:'Kroko API Key',
    KOKORO_API_KEY:'Kokoro API Key', CARTESIA_API_KEY:'Cartesia API Key',
};

export function providerKeyFields(providers: Record<string,unknown> = {}): Record<string,string> {
    const result = {...sharedKeys};
    for (const raw of Object.values(providers)) {
        if (!raw || typeof raw !== 'object') continue;
        const provider = raw as Record<string,unknown>;
        const reference = typeof provider.api_key === 'string' ? /^\$\{([A-Za-z_][A-Za-z_0-9]*)(?::-[^}]*)?\}$/.exec(provider.api_key)?.[1] : null;
        for (const key of [provider.api_key_env,reference]) {
            if (typeof key === 'string' && /^[A-Za-z_][A-Za-z_0-9]*$/.test(key) && !Object.prototype.hasOwnProperty.call(result,key)) {
                Object.defineProperty(result,key,{value:key,enumerable:true});
            }
        }
    }
    return result;
}
