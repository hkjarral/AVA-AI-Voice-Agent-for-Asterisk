import { describe, expect, it } from 'vitest';
import { enginePipelinesFromLiveSnapshot, pipelineLLMRowsForLocalStatus, pipelineLLMStatuses } from './liveStatus';

describe('pipelineLLMStatuses', () => {
    it('reports a healthy external LLM used by a local hybrid pipeline as ok', () => {
        const result = pipelineLLMStatuses({
            local_hybrid: { stt: 'local_stt', llm: 'openai_llm', tts: 'local_tts', valid: true, healthy: true, failures: [] },
        });
        expect(result).toEqual({
            external: [{ pipeline: 'local_hybrid', llm: 'openai_llm', state: 'ok' }],
            localLLMUsed: false,
        });
    });

    it('marks the LLM as error only when its own check failed', () => {
        const { external } = pipelineLLMStatuses({
            llm_down: {
                stt: 'local_stt', llm: 'openai_llm', tts: 'local_tts', valid: true, healthy: false,
                failures: [{ component: 'llm', key: 'openai_llm', error: 'Connection failed' }],
            },
            stt_down: {
                stt: 'local_stt', llm: 'openai_llm', tts: 'local_tts', valid: true, healthy: false,
                failures: [{ component: 'stt', key: 'local_stt', error: 'down' }],
            },
            invalid: { stt: 'local_stt', llm: 'openai_llm', tts: 'local_tts', valid: false, healthy: false, error: 'bad', failures: [] },
            unchecked: { stt: 'local_stt', llm: 'openai_llm', tts: 'local_tts' },
        });
        expect(external.map(row => [row.pipeline, row.state, row.error])).toEqual([
            ['llm_down', 'error', 'Connection failed'],
            ['stt_down', 'ok', undefined],
            ['invalid', 'unknown', 'bad'],
            ['unchecked', 'unknown', undefined],
        ]);
    });

    it('flags pipelines that use the local LLM and ignores pipelines without local components', () => {
        const result = pipelineLLMStatuses({
            local_only: { stt: 'local_stt', llm: 'local_llm', tts: 'local_tts', valid: true, healthy: true },
            cloud: { stt: 'deepgram_stt', llm: 'openai_llm', tts: 'openai_tts', valid: true, healthy: true },
        });
        expect(result).toEqual({ external: [], localLLMUsed: true });
        expect(pipelineLLMStatuses(null)).toEqual({ external: [], localLLMUsed: false });
    });
});

describe('enginePipelinesFromLiveSnapshot', () => {
    it('reads pipelines from a fresh ai_engine component only', () => {
        const pipelines = { p: { llm: 'openai_llm' } };
        expect(enginePipelinesFromLiveSnapshot({ components: { ai_engine: { details: { pipelines } } } })).toBe(pipelines);
        expect(enginePipelinesFromLiveSnapshot({ components: { ai_engine: { freshness: 'expired', details: { pipelines } } } })).toBeNull();
        expect(enginePipelinesFromLiveSnapshot({})).toBeNull();
    });
});

describe('pipelineLLMRowsForLocalStatus', () => {
    const hybrid = { local_hybrid: { stt: 'local_stt', llm: 'openai_llm', tts: 'local_tts', valid: true, healthy: true, failures: [] } };

    it('replaces the local LLM row in minimal mode from either status shape', () => {
        // Live-status keeps runtime_mode at the top level; /api/system/health nests it in config.
        expect(pipelineLLMRowsForLocalStatus({ runtime_mode: 'minimal' }, hybrid)).toHaveLength(1);
        expect(pipelineLLMRowsForLocalStatus({ config: { runtime_mode: 'minimal' } }, hybrid)).toHaveLength(1);
    });

    it('keeps the local LLM row in full mode, without pipelines, or when a pipeline uses the local LLM', () => {
        expect(pipelineLLMRowsForLocalStatus({ runtime_mode: 'full' }, hybrid)).toBeNull();
        expect(pipelineLLMRowsForLocalStatus({ runtime_mode: 'minimal' }, null)).toBeNull();
        expect(pipelineLLMRowsForLocalStatus({ runtime_mode: 'minimal' }, {
            ...hybrid,
            local_full: { stt: 'local_stt', llm: 'local_llm', tts: 'local_tts' },
        })).toBeNull();
    });
});
