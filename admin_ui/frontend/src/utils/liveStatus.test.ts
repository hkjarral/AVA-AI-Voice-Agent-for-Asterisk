import { describe, expect, it } from 'vitest';
import { pipelineLLMCheck, pipelineLLMInUse, pipelineLLMLimits } from './liveStatus';

const llm = { pipeline: 'local_hybrid', provider: 'native_llm', type: 'openai', local: false, model: 'big-model', max_tokens: 200, context: null, check: 'ok' as const };

describe('pipelineLLMInUse', () => {
    it('returns the pipeline LLM in minimal mode from probe or pushed details', () => {
        expect(pipelineLLMInUse({ runtime_mode: 'minimal', pipeline_llm: llm })).toBe(llm);
        expect(pipelineLLMInUse({ config: { runtime_mode: 'minimal' }, pipeline_llm: llm })).toBe(llm);
    });

    it('keeps the built-in LLM in full mode, without a pipeline, or when the pipeline uses it', () => {
        expect(pipelineLLMInUse({ runtime_mode: 'full', pipeline_llm: llm })).toBeNull();
        expect(pipelineLLMInUse({ runtime_mode: 'minimal', pipeline_llm: null })).toBeNull();
        expect(pipelineLLMInUse({ runtime_mode: 'minimal', pipeline_llm: { ...llm, provider: 'local_llm', type: 'local', local: true } })).toBeNull();
        expect(pipelineLLMInUse(null)).toBeNull();
        expect(pipelineLLMInUse({ runtime_mode: 'minimal', pipeline_llm: { ...llm, builtin_llm_needed: true } })).toBeNull();
    });
});

describe('pipelineLLMLimits', () => {
    it('shows model, reply limit and where the context is set', () => {
        expect(pipelineLLMLimits(llm)).toBe('big-model · max 200 tokens · context is set on the LLM server');
        expect(pipelineLLMLimits({ ...llm, model: null, max_tokens: null, context: 8192 })).toBe('model not set · max tokens not set · context 8192');
        expect(pipelineLLMLimits({ ...llm, model: '${LLM_MODEL}', max_tokens: '${LLM_MAX:-200}', context: '${LLM_CTX}' })).toBe('model set by env · max tokens set by env · context set by env');
    });

    it('reports the engine check result', () => {
        expect(pipelineLLMCheck(llm)).toBe('Passed the AI Engine pipeline check');
        expect(pipelineLLMCheck({ ...llm, check: 'error', error: 'Connection refused' })).toBe('AI Engine pipeline check failed: Connection refused');
        expect(pipelineLLMCheck({ ...llm, check: 'unknown' })).toBe('Not checked yet');
    });
});
