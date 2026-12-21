// @vitest-environment jsdom
import { act, renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { savedPipelineLLM, pipelineLLMLimits, agePipelineUsage, useExpiringPipelineLLM, localAIStatusFromLiveSnapshot, compareLiveObservations } from './liveStatus';

const llm = { pipeline: 'local_hybrid', provider: 'native_llm', type: 'openai', local: false, model: 'big-model', max_tokens: 200, context: null, builtin_llm_needed: false, usage_valid_for_ms: 30000 };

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

it('ages a bounded usage proof without renewing it or losing saved limits', () => {
    const details = {runtime_mode: 'minimal', pipeline_llm: {...llm, usage_valid_for_ms: 1000}};
    expect(savedPipelineLLM(agePipelineUsage(details, 999))).not.toBeNull();
    const expired = agePipelineUsage(details, 1000);
    expect(savedPipelineLLM(expired)).toBeNull();
    expect(expired.pipeline_llm.model).toBe('big-model');
    for (const ttl of [undefined, 0, -1, NaN, Infinity, '1000']) {
        expect(savedPipelineLLM({...details, pipeline_llm: {...llm, usage_valid_for_ms: ttl as number}})).toBeNull();
    }
});

it('rearms an early expiry wake using monotonic elapsed time', () => {
    vi.useFakeTimers();
    let now = 0;
    vi.spyOn(performance, 'now').mockImplementation(() => now);
    const value={...llm,usage_valid_for_ms:1000};
    const view=renderHook(()=>useExpiringPipelineLLM(value));
    try {
        now=500;
        act(()=>vi.advanceTimersByTime(1000));
        expect(view.result.current).toBe(value);
        now=1001;
        act(()=>vi.advanceTimersByTime(500));
        expect(view.result.current).toBeNull();
        expect(vi.getTimerCount()).toBe(0);
    } finally { view.unmount();vi.restoreAllMocks();vi.useRealTimers(); }
});
it('does not compare server and browser wall clocks for usage lifetime',()=>{
 for(const generated_at of ['2000-01-01T00:00:00Z','2099-01-01T00:00:00Z']){
  const result=localAIStatusFromLiveSnapshot({generated_at,components:{local_ai_server:{state:'ready',details:{runtime_mode:'minimal',pipeline_llm:llm}}}},1000);
  expect(result?.details.pipeline_llm.usage_valid_for_ms).toBe(29000);
 }
});

it('orders delayed SSE against HTTP and permits a newer server epoch',()=>{
 const http={generated_at:'2026-12-21T10:00:02Z',event_id:100,observed_at_monotonic_ms:1000};
 expect(compareLiveObservations({generated_at:'2026-12-21T10:00:01Z',event_id:200,observed_at_monotonic_ms:2000},http)).toBeLessThan(0);
 expect(compareLiveObservations({generated_at:'2026-12-21T10:00:03Z',event_id:0,observed_at_monotonic_ms:2000},http)).toBeGreaterThan(0);
 expect(compareLiveObservations({...http,event_id:101},http)).toBeGreaterThan(0);
 expect(compareLiveObservations({observed_at_monotonic_ms:2000},{observed_at_monotonic_ms:1000})).toBeGreaterThan(0);
});
