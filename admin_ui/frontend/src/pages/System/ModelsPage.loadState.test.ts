import { describe, expect, it } from 'vitest';
import { contextOptions, loadState } from './ModelsPage';

const models = (loaded: boolean, path = '/app/models/x') => ({
    stt: { path, loaded }, llm: { path, loaded }, tts: { path, loaded },
});

describe('loadState (three-tier load status)', () => {
    it('is neutral while the server is being checked', () => {
        expect(loadState('stt', { serverStatus: 'loading', runtimeMode: null, models: null })).toEqual({ tone: 'neutral', label: 'Checking…' });
    });

    it('is green Loaded when the server is connected or degraded and the engine is loaded', () => {
        for (const serverStatus of ['connected', 'degraded'] as const) {
            expect(loadState('tts', { serverStatus, runtimeMode: 'full', models: models(true) })).toEqual({ tone: 'completed', label: 'Loaded' });
        }
    });

    it('is amber Not loaded for an expected gap', () => {
        const amber = { tone: 'abandoned', label: 'Not loaded' };
        expect(loadState('stt', { serverStatus: 'degraded', runtimeMode: 'full', models: models(false) })).toEqual(amber);
        expect(loadState('llm', { serverStatus: 'connected', runtimeMode: 'minimal', models: models(false) })).toEqual(amber);
        expect(loadState('tts', { serverStatus: 'connected', runtimeMode: 'full', models: models(false, '') })).toEqual(amber);
        expect(loadState('stt', { serverStatus: 'connected', runtimeMode: 'full', models: null })).toEqual(amber);
    });

    it('is red for a blocker', () => {
        expect(loadState('stt', { serverStatus: 'connected', runtimeMode: 'full', models: models(false) })).toEqual({ tone: 'failed', label: 'Not loaded' });
        // Minimal mode only excuses the LLM.
        expect(loadState('stt', { serverStatus: 'connected', runtimeMode: 'minimal', models: models(false) })).toEqual({ tone: 'failed', label: 'Not loaded' });
        expect(loadState('llm', { serverStatus: 'error', runtimeMode: 'full', models: models(true) })).toEqual({ tone: 'failed', label: 'Unreachable' });
    });

    it('does not excuse a remote LLM in minimal mode: it should be reachable', () => {
        const remote = (loaded: boolean) => ({ ...models(loaded), llm: { path: 'shared-llm', loaded, backend: 'openai_compatible' } });
        expect(loadState('llm', { serverStatus: 'connected', runtimeMode: 'minimal', models: remote(true) })).toEqual({ tone: 'completed', label: 'Loaded' });
        expect(loadState('llm', { serverStatus: 'connected', runtimeMode: 'minimal', models: remote(false) })).toEqual({ tone: 'failed', label: 'Not loaded' });
        // An unreachable remote makes the server degraded; that is still a failure, not an expected gap.
        expect(loadState('llm', { serverStatus: 'degraded', runtimeMode: 'full', models: remote(false) })).toEqual({ tone: 'failed', label: 'Not loaded' });
        const emptyPath = { ...models(false), llm: { path: '', loaded: false, backend: 'openai_compatible' } };
        expect(loadState('llm', { serverStatus: 'connected', runtimeMode: 'minimal', models: emptyPath })).toEqual({ tone: 'failed', label: 'Not loaded' });
    });
});

describe('contextOptions', () => {
    it('adds an active context that is not a preset, such as the remote default', () => {
        expect(contextOptions(8192)).toEqual([768, 1024, 1536, 2048, 3072, 4096, 8192]);
        expect(contextOptions(1280)).toEqual([768, 1024, 1280, 1536, 2048, 3072, 4096]);
        expect(contextOptions(2048)).toEqual([768, 1024, 1536, 2048, 3072, 4096]);
        expect(contextOptions(undefined)).toEqual([768, 1024, 1536, 2048, 3072, 4096]);
    });
});
