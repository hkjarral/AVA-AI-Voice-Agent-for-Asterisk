import { useEffect, useMemo, useState } from 'react';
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
        details: agePipelineUsage(component.details || {}, Number.isFinite(Date.parse(snapshot?.generated_at)) ? Math.max(0, Date.now() - Date.parse(snapshot.generated_at)) : Infinity),
    };
};

/** The saved default pipeline's LLM configuration as reported by live-status (`local_ai_server.details.pipeline_llm`). */
export interface PipelineLLM {
    pipeline: string;
    provider: string;
    type?: string | null;
    local?: boolean;
    model?: string | null;
    max_tokens?: number | string | null;
    temperature?: number | string | null;
    context?: number | string | null;
    /** Another enabled pipeline or local full agent needs the built-in LLM (the Dashboard's rule). */
    builtin_llm_needed?: boolean;
    usage_valid_for_ms?: number;
}

/** Saved pipeline configuration only; this is not evidence of active settings or readiness. */
export const savedPipelineLLM = (details?: { pipeline_llm?: PipelineLLM | null; runtime_mode?: string | null; config?: { runtime_mode?: string | null } } | null): PipelineLLM | null => {
    const llm = details?.pipeline_llm;
    const runtimeMode = details?.runtime_mode || details?.config?.runtime_mode;
    return runtimeMode === 'minimal' && llm?.provider && llm.local === false && llm.builtin_llm_needed === false && typeof llm.usage_valid_for_ms === 'number' && Number.isFinite(llm.usage_valid_for_ms) && llm.usage_valid_for_ms > 0 ? llm : null;
};

// YAML values are not env-resolved here, so `${VAR:-x}` placeholders are shown as env-controlled.
const fromEnv = (value: unknown) => typeof value === 'string' && value.includes('${');

export const pipelineLLMLimits = (llm: PipelineLLM): string => [
    fromEnv(llm.model) ? 'model set by env' : llm.model || 'model not set',
    fromEnv(llm.max_tokens) ? 'max tokens set by env' : llm.max_tokens != null ? `max ${llm.max_tokens} tokens` : 'max tokens not set',
    fromEnv(llm.context) ? 'context set by env' : llm.context != null ? `context ${llm.context}` : 'context is set on the LLM server',
].join(' · ');

/** Consume a remaining server TTL; never renew it while retaining cached details. */
export function agePipelineUsage(details: Record<string, any>, elapsedMs: number): Record<string, any> {
    const llm = details.pipeline_llm;
    if (!llm) return details;
    const ttl = llm.usage_valid_for_ms;
    const remaining = typeof ttl === 'number' && Number.isFinite(ttl) ? Math.max(0, ttl - Math.max(0, elapsedMs)) : 0;
    return {...details, pipeline_llm: {...llm, usage_valid_for_ms: remaining}};
}

export function useExpiringPipelineLLM(llm: PipelineLLM | null): PipelineLLM | null {
    const [, tick] = useState(0);
    const deadline = useMemo(() => Date.now() + (llm?.usage_valid_for_ms || 0), [llm]);
    useEffect(() => {
        if (!llm) return;
        const refresh = () => tick(value => value + 1);
        const timer = setTimeout(refresh, Math.max(0, deadline - Date.now()));
        document.addEventListener('visibilitychange', refresh);
        return () => { clearTimeout(timer); document.removeEventListener('visibilitychange', refresh); };
    }, [deadline, llm]);
    return llm && Date.now() < deadline ? llm : null;
}
