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

export interface PipelineLLMStatus {
    pipeline: string;
    llm: string;
    state: 'ok' | 'error' | 'unknown';
    error?: string;
}

interface EnginePipelineInfo {
    stt?: string | null;
    llm?: string | null;
    tts?: string | null;
    valid?: boolean;
    healthy?: boolean;
    error?: string | null;
    failures?: Array<{ component?: string; error?: string | null }>;
}

const isLocalComponent = (key: unknown) => String(key || '').startsWith('local_');

/**
 * LLMs that pipelines built on Local AI Server STT/TTS actually call, with the
 * AI Engine's pipeline connectivity result. Used when Local AI Server runs in
 * minimal mode and its own (unused) LLM is intentionally not loaded.
 * The engine validates pipelines at startup and re-checks only unhealthy local
 * pipelines, and some adapters check only URL and credentials, so 'ok' means
 * "passed the engine's last check", not a live probe.
 */
export const pipelineLLMStatuses = (pipelines: unknown): { external: PipelineLLMStatus[]; localLLMUsed: boolean } => {
    const external: PipelineLLMStatus[] = [];
    let localLLMUsed = false;
    for (const [pipeline, info] of Object.entries((pipelines && typeof pipelines === 'object' ? pipelines : {}) as Record<string, EnginePipelineInfo | null>)) {
        if (!info || !(isLocalComponent(info.stt) || isLocalComponent(info.tts) || isLocalComponent(info.llm))) continue;
        if (isLocalComponent(info.llm)) {
            localLLMUsed = true;
            continue;
        }
        if (!info.llm) continue;
        const failures = Array.isArray(info.failures) ? info.failures : [];
        const failure = failures.find(f => f?.component === 'llm');
        let state: PipelineLLMStatus['state'] = 'unknown';
        let error: string | undefined;
        if (info.valid === false) {
            // Config error that may concern any component: the LLM was not checked.
            error = info.error || 'Pipeline configuration is invalid';
        } else if (failure) {
            state = 'error';
            error = failure.error || 'Connectivity check failed';
        } else if (info.healthy === true || failures.length > 0) {
            // Other components failed, but the LLM itself passed its check.
            state = 'ok';
        }
        external.push({ pipeline, llm: String(info.llm), state, ...(error ? { error } : {}) });
    }
    return { external, localLLMUsed };
};

export const enginePipelinesFromLiveSnapshot = (snapshot: any): Record<string, unknown> | null => {
    const component: LiveStatusComponentLike | undefined =
        snapshot?.components?.ai_engine || snapshot?.ai_engine;
    if (!component || component.freshness === 'expired') return null;
    return component.details?.pipelines || null;
};

/** Pipeline LLM rows to show instead of Local AI's own LLM row, or null to keep that row. */
export const pipelineLLMRowsForLocalStatus = (localStatus: any, pipelines: unknown): PipelineLLMStatus[] | null => {
    const runtimeMode = localStatus?.config?.runtime_mode || localStatus?.runtime_mode;
    if (runtimeMode !== 'minimal') return null;
    const { external, localLLMUsed } = pipelineLLMStatuses(pipelines);
    return external.length > 0 && !localLLMUsed ? external : null;
};
