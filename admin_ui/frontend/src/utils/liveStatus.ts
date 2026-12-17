export interface LiveStatusComponentLike {
    state?: string;
    freshness?: string;
    details?: Record<string, any>;
}

export interface LocalAILiveStatus {
    connected: boolean;
    degraded: boolean;
    state: string;
    details: Record<string, any>;
}

export const localAIStatusFromLiveSnapshot = (snapshot: any): LocalAILiveStatus | null => {
    const component: LiveStatusComponentLike | undefined =
        snapshot?.components?.local_ai_server || snapshot?.local_ai_server;
    if (!component || component.freshness === 'expired') return null;

    const state = String(component.state || 'unknown');
    const connected = state === 'ready' || state === 'degraded';
    if (!connected && !['error', 'unreachable'].includes(state)) return null;

    return {
        connected,
        degraded: state === 'degraded',
        state,
        details: component.details || {},
    };
};

/** The default pipeline's LLM as reported by live-status (`local_ai_server.details.pipeline_llm`). */
export interface PipelineLLM {
    pipeline: string;
    provider: string;
    type?: string | null;
    local?: boolean;
    model?: string | null;
    max_tokens?: number | string | null;
    temperature?: number | string | null;
    context?: number | string | null;
    check?: 'ok' | 'error' | 'unknown';
    error?: string | null;
    /** Another enabled pipeline or local full agent needs the built-in LLM (the Dashboard's rule). */
    builtin_llm_needed?: boolean;
}

/**
 * The LLM calls use instead of Local AI's built-in one: set only in minimal mode
 * (the built-in LLM is intentionally not loaded) when the default pipeline uses
 * another LLM provider and nothing else needs the built-in one. Accepts probe details and pushed details (config.runtime_mode).
 */
export const pipelineLLMInUse = (details?: { pipeline_llm?: PipelineLLM | null; runtime_mode?: string | null; config?: { runtime_mode?: string | null } } | null): PipelineLLM | null => {
    const llm = details?.pipeline_llm;
    const runtimeMode = details?.runtime_mode || details?.config?.runtime_mode;
    return runtimeMode === 'minimal' && llm?.provider && !llm.local && !llm.builtin_llm_needed ? llm : null;
};

// YAML values are not env-resolved here, so `${VAR:-x}` placeholders are shown as env-controlled.
const fromEnv = (value: unknown) => typeof value === 'string' && value.includes('${');

export const pipelineLLMLimits = (llm: PipelineLLM): string => [
    fromEnv(llm.model) ? 'model set by env' : llm.model || 'model not set',
    fromEnv(llm.max_tokens) ? 'max tokens set by env' : llm.max_tokens != null ? `max ${llm.max_tokens} tokens` : 'max tokens not set',
    fromEnv(llm.context) ? 'context set by env' : llm.context != null ? `context ${llm.context}` : 'context is set on the LLM server',
].join(' · ');

export const pipelineLLMCheck = (llm: PipelineLLM): string =>
    llm.check === 'ok' ? 'Passed the AI Engine pipeline check' : llm.check === 'error' ? `AI Engine pipeline check failed: ${llm.error || 'unknown error'}` : llm.error || 'Not checked yet';
