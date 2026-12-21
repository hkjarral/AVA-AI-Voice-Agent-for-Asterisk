import { describe, expect, it } from 'vitest';
import { savedPipelineLLM, pipelineLLMLimits } from './liveStatus';

const llm = { pipeline: 'local_hybrid', provider: 'native_llm', type: 'openai', local: false, model: 'big-model', max_tokens: 200, context: null, builtin_llm_needed: false };

describe('savedPipelineLLM', () => {
    it('returns saved pipeline configuration in minimal mode from probe or pushed details', () => {
        expect(savedPipelineLLM({ runtime_mode: 'minimal', pipeline_llm: llm })).toBe(llm);
        expect(savedPipelineLLM({ config: { runtime_mode: 'minimal' }, pipeline_llm: llm })).toBe(llm);
    });

    it('keeps the built-in LLM in full mode, without a pipeline, or when the pipeline uses it', () => {
        expect(savedPipelineLLM({ runtime_mode: 'full', pipeline_llm: llm })).toBeNull();
        expect(savedPipelineLLM({ runtime_mode: 'minimal', pipeline_llm: null })).toBeNull();
        expect(savedPipelineLLM({ runtime_mode: 'minimal', pipeline_llm: { ...llm, provider: 'local_llm', type: 'local', local: true } })).toBeNull();
        expect(savedPipelineLLM(null)).toBeNull();
        expect(savedPipelineLLM({ runtime_mode: 'minimal', pipeline_llm: { ...llm, builtin_llm_needed: true } })).toBeNull();
        expect(savedPipelineLLM({ runtime_mode: 'minimal', pipeline_llm: { ...llm, builtin_llm_needed: undefined } })).toBeNull();
        expect(savedPipelineLLM({ runtime_mode: 'minimal', pipeline_llm: { ...llm, local: undefined } })).toBeNull();
    });
});

describe('pipelineLLMLimits', () => {
    it('shows model, reply limit and where the context is set', () => {
        expect(pipelineLLMLimits(llm)).toBe('big-model · max 200 tokens · context is set on the LLM server');
        expect(pipelineLLMLimits({ ...llm, model: null, max_tokens: null, context: 8192 })).toBe('model not set · max tokens not set · context 8192');
        expect(pipelineLLMLimits({ ...llm, model: '${LLM_MODEL}', max_tokens: '${LLM_MAX:-200}', context: '${LLM_CTX}' })).toBe('model set by env · max tokens set by env · context set by env');
    });
});
