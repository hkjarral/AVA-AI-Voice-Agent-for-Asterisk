// @vitest-environment jsdom

import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import yaml from 'js-yaml';
import BargeInPage from './BargeInPage';

type TestConfig = {
    barge_in: Record<string, unknown>;
    providers: Record<string, unknown>;
};
type ApplyMethod = 'none' | 'hot_reload' | 'restart';
// restart, apply and method are what the hook last returned to the page. server is
// what GET /api/system/config-state reports now, and only refetch copies it across.
const state = vi.hoisted(() => ({
    disk: {} as TestConfig,
    restart: false,
    apply: false,
    method: 'none' as ApplyMethod,
    server: { restart: false, apply: false, method: 'none' as ApplyMethod },
    reloadPartial: false,
    stale: false,
    onVerifiedState: undefined as undefined | ((snapshot: { restart_required: boolean }) => void),
    post: vi.fn(),
    refetch: vi.fn(),
}));
vi.mock('axios', () => ({ default: { post: state.post } }));
vi.mock('sonner', () => ({ toast: { custom: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock('../../hooks/useRestartRequired', () => ({
    useRestartRequired: (onVerifiedState?: (snapshot: { restart_required: boolean }) => void) => {
        state.onVerifiedState = onVerifiedState;
        return {
            restartRequired: state.restart,
            applyRequired: state.apply,
            recommendedApplyMethod: state.method,
            stateStale: state.stale,
            refetch: state.refetch,
        };
    },
}));
vi.mock('../../utils/configCache', () => ({
    getCachedConfig: () => ({ config: structuredClone(state.disk), yamlError: null }),
    loadConfigYaml: vi.fn(async () => ({ config: structuredClone(state.disk), yamlError: null })),
}));

const RELOAD_URL = '/api/system/containers/ai_engine/reload';
const RESTART_URL = '/api/system/containers/ai_engine/restart?force=false';
const preGreeting = () => screen.getByLabelText('Pre-Greeting Input Suppress (ms)');
const save = () => screen.getByRole('button', { name: 'Save Changes' });
const postedUrls = () => state.post.mock.calls.map(call => call[0]);
const FIELD_ERROR = 'Enter a whole number from 0 to 10000 ms.';
const SAVE_REASON = `Pre-Greeting Input Suppress (ms): ${FIELD_ERROR}`;
/** Render the page and wait for the cached configuration to settle. */
async function open() {
    const result = render(<BargeInPage />);
    // Settle the initial cache load before editing.
    await waitFor(() => expect(preGreeting()).toBeInTheDocument());
    await Promise.resolve();
    return result;
}

/** Set the engine apply state on the server only. The page sees it after a refetch. */
function serverState(restart: boolean, apply: boolean, method: ApplyMethod) {
    state.server = { restart, apply, method };
}

/** Set the engine apply state on the server and in the hook, as when the page opens. */
function pending(restart: boolean, apply: boolean, method: ApplyMethod) {
    serverState(restart, apply, method);
    state.restart = restart;
    state.apply = apply;
    state.method = method;
}

beforeEach(() => {
    vi.clearAllMocks();
    pending(false, false, 'none');
    state.reloadPartial = false;
    state.stale = false;
    state.onVerifiedState = undefined;
    state.disk = {
        barge_in: { enabled: true, post_tts_end_protection_ms: 250, custom_yaml_setting: 'preserve' },
        providers: { named: { type: 'google_live', enabled: true } },
    };
    state.post.mockImplementation(fakePost);
    state.refetch.mockImplementation(async () => {
        state.restart = state.server.restart;
        state.apply = state.server.apply;
        state.method = state.server.method;
        state.stale = false;
        state.onVerifiedState?.({ restart_required: state.restart });
    });
});

/**
 * Stand in for the backend. A Barge-in-only save is hot reloadable, so it
 * reports apply required, no restart and hot reload, unless a restart is
 * already pending, which the backend reconciles to a restart. A partial hot
 * reload leaves a deferred restart, as the engine reports after one.
 */
async function fakePost(url: string, payload?: { content: string }) {
    if (url === '/api/config/yaml') {
        state.disk = yaml.load(payload!.content) as TestConfig;
        if (state.server.restart) {
            serverState(true, true, 'restart');
            return { data: { restart_required: true, recommended_apply_method: 'restart' } };
        }
        serverState(false, true, 'hot_reload');
        return { data: { restart_required: false, recommended_apply_method: 'hot_reload' } };
    }
    if (url === RELOAD_URL && state.reloadPartial) {
        serverState(true, false, 'restart');
        return { data: { status: 'partial', restart_required: true } };
    }
    serverState(false, false, 'none');
    return { data: { status: 'success', restart_required: false } };
}
afterEach(cleanup);

describe('pre-greeting input suppression', () => {
    it('displays the backend default without inserting the key on an unrelated save', async () => {
        await open();
        expect(preGreeting()).toHaveValue(8000);
        fireEvent.change(screen.getByLabelText('Cooldown (ms)'), { target: { value: '700' } });
        fireEvent.click(save());
        await waitFor(() => expect(state.post).toHaveBeenCalledOnce());
        expect(state.disk.barge_in).not.toHaveProperty('pre_greeting_input_suppress_ms');
        expect(state.disk.barge_in.cooldown_ms).toBe(700);
        expect(state.disk.barge_in.custom_yaml_setting).toBe('preserve');
    });

    it.each([0, 1200, 10000])('saves and reopens %i ms without changing other settings', async value => {
        const oldProviders = structuredClone(state.disk.providers);
        const view = await open();
        fireEvent.change(preGreeting(), { target: { value: String(value) } });
        fireEvent.click(save());
        await waitFor(() => expect(state.post).toHaveBeenCalledOnce());
        expect(state.disk.barge_in.pre_greeting_input_suppress_ms).toBe(value);
        expect(state.disk.barge_in.post_tts_end_protection_ms).toBe(250);
        expect(state.disk.providers).toEqual(oldProviders);
        expect(postedUrls()).toEqual(['/api/config/yaml']); // save never reloads or restarts
        expect(await screen.findByText(/Apply Changes to hot reload AI Engine/)).toBeInTheDocument();
        view.unmount();
        await open();
        expect(preGreeting()).toHaveValue(value);
    });

    it.each(['', '-1', '10001', '1.5'])('rejects invalid value %j without truncation or a save', async raw => {
        await open();
        fireEvent.change(preGreeting(), { target: { value: raw } });
        expect(preGreeting()).toHaveAttribute('aria-invalid', 'true');
        expect(screen.getByText(FIELD_ERROR)).toBeInTheDocument();
        expect(screen.getByText(SAVE_REASON)).toBeInTheDocument();
        expect(save()).toBeDisabled();
        fireEvent.click(save());
        expect(state.post).not.toHaveBeenCalled();
    });

    it('permits recovery from an invalid value', async () => {
        await open();
        fireEvent.change(preGreeting(), { target: { value: '10001' } });
        expect(save()).toBeDisabled();
        fireEvent.change(preGreeting(), { target: { value: '0' } });
        expect(save()).toBeEnabled();
        expect(preGreeting()).toHaveValue(0);
    });

    it('keeps the advanced section collapsed while the saved value is valid', async () => {
        state.disk.barge_in.pre_greeting_input_suppress_ms = 1200;
        await open();
        expect(preGreeting().closest('details')).not.toHaveAttribute('open');
        expect(save()).toBeDisabled(); // Native settings disable saving an unchanged draft.
    });

    it.each([20000, -1, '2500'])('opens the advanced section to show why Save is disabled for saved value %j', async saved => {
        state.disk.barge_in.pre_greeting_input_suppress_ms = saved;
        await open();
        expect(save()).toBeDisabled();
        expect(preGreeting().closest('details')).toHaveAttribute('open');
        expect(preGreeting()).toHaveAttribute('aria-invalid', 'true');
        expect(screen.getByText(FIELD_ERROR)).toBeInTheDocument();
    });

    it('keeps the reason next to Save after the section is collapsed', async () => {
        state.disk.barge_in.pre_greeting_input_suppress_ms = 20000;
        await open();
        const details = preGreeting().closest('details')!;
        expect(details).toHaveAttribute('open');
        details.open = false;
        fireEvent(details, new Event('toggle'));
        await waitFor(() => expect(details).not.toHaveAttribute('open'));
        expect(screen.getByText(FIELD_ERROR)).not.toBeVisible();
        expect(screen.getByText(SAVE_REASON)).toBeVisible();
        expect(save()).toBeDisabled();
        expect(save()).toHaveAccessibleDescription(SAVE_REASON);
    });

    it.each([
        [null, ''],
        ['soon', ''],
        ['2500', '2500'],
    ])('shows saved value %j without the default and with the error', async (saved, shown) => {
        state.disk.barge_in.pre_greeting_input_suppress_ms = saved;
        await open();
        expect(preGreeting()).toHaveDisplayValue(shown);
        expect(preGreeting()).toHaveAttribute('aria-invalid', 'true');
        expect(screen.getByText(FIELD_ERROR)).toBeInTheDocument();
        expect(save()).toBeDisabled();
    });

    it('preserves a YAML-created zero value', async () => {
        state.disk.barge_in.pre_greeting_input_suppress_ms = 0;
        await open();
        expect(preGreeting()).toHaveValue(0);
    });
});

describe('apply after a Barge-in save', () => {
    it('offers Apply Changes after a save and applies it by hot reload', async () => {
        await open();
        expect(screen.queryByRole('button', { name: 'Apply Changes' })).not.toBeInTheDocument();
        fireEvent.change(preGreeting(), { target: { value: '1200' } });
        fireEvent.click(save());
        fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml', RELOAD_URL]));
        expect(postedUrls()).not.toContain(RESTART_URL);
        await waitFor(() => expect(screen.queryByRole('button', { name: 'Apply Changes' })).not.toBeInTheDocument());
    });

    it('shows a pending hot reload when the page opens without a save', async () => {
        pending(false, true, 'hot_reload');
        await open();
        expect(screen.getByText(/Apply Changes to hot reload AI Engine/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Apply Changes' }));
        await waitFor(() => expect(postedUrls()).toEqual([RELOAD_URL]));
    });

    it('offers Restart AI Engine while a restart is pending, including after a save', async () => {
        pending(true, false, 'restart');
        await open();
        expect(screen.getByText(/require an AI Engine restart/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Apply Changes' })).not.toBeInTheDocument();
        fireEvent.change(preGreeting(), { target: { value: '1200' } });
        fireEvent.click(save());
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml']));
        fireEvent.click(await screen.findByRole('button', { name: 'Restart AI Engine' }));
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml', RESTART_URL]));
    });

    it('switches to Restart AI Engine when a hot reload applies only partially', async () => {
        state.reloadPartial = true;
        await open();
        fireEvent.change(preGreeting(), { target: { value: '1200' } });
        fireEvent.click(save());
        fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Restart AI Engine' }));
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml', RELOAD_URL, RESTART_URL]));
    });

    it('keeps offering Restart AI Engine after a partial hot reload whose status refresh fails', async () => {
        state.reloadPartial = true;
        await open();
        fireEvent.change(preGreeting(), { target: { value: '1200' } });
        fireEvent.click(save());
        const apply = await screen.findByRole('button', { name: 'Apply Changes' });
        // The refresh after the partial reload fails, so the hook keeps its last state and marks it stale.
        state.refetch.mockImplementationOnce(async () => {
            state.stale = true;
        });
        fireEvent.click(apply);
        const restart = await screen.findByRole('button', { name: 'Restart AI Engine' });
        expect(screen.getByText(/Status refresh failed; showing the last known action\./)).toBeInTheDocument();
        fireEvent.click(restart);
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml', RELOAD_URL, RESTART_URL]));
    });

    it('still offers Apply Changes for a pending hot reload when the status is stale', async () => {
        pending(false, true, 'hot_reload');
        state.stale = true;
        await open();
        expect(screen.getByText(/Status refresh failed; showing the last known action\./)).toBeInTheDocument();
        fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
        await waitFor(() => expect(postedUrls()).toEqual([RELOAD_URL]));
    });

    it.each([false, true])('forgets a cleared restart after a successful refresh (initial refresh failed: %s)', async failed => {
        state.reloadPartial = true;
        const view = await open();
        fireEvent.change(preGreeting(), { target: { value: '1200' } });
        fireEvent.click(save());
        const apply = await screen.findByRole('button', { name: 'Apply Changes' });
        if (failed) {
            state.refetch.mockImplementationOnce(async () => { state.stale = true; });
        }
        fireEvent.click(apply);
        await screen.findByRole('button', { name: 'Restart AI Engine' });

        // Another tab restarts the engine; a later edit needs only hot reload.
        pending(false, true, 'hot_reload');
        state.stale = false;
        await act(async () => { state.onVerifiedState?.({ restart_required: false }); });
        view.rerender(<BargeInPage />);
        await screen.findByRole('button', { name: 'Apply Changes' });
        state.stale = true;
        view.rerender(<BargeInPage />);
        state.reloadPartial = false;
        fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml', RELOAD_URL, RELOAD_URL]));
        expect(postedUrls()).not.toContain(RESTART_URL);
    });

    it('clears a partial-reload fallback when a successful refresh keeps the same status flags', async () => {
        state.reloadPartial = true;
        const view = await open();
        fireEvent.change(preGreeting(), { target: { value: '1200' } });
        fireEvent.click(save());
        const apply = await screen.findByRole('button', { name: 'Apply Changes' });
        state.refetch.mockImplementationOnce(async () => {
            // The engine was restarted elsewhere before this response. The hook
            // was already showing these flags before the partial reload.
            pending(false, true, 'hot_reload');
            state.stale = false;
            state.onVerifiedState?.({ restart_required: false });
        });
        fireEvent.click(apply);
        await waitFor(() => expect(postedUrls()).toEqual(['/api/config/yaml', RELOAD_URL]));
        state.stale = true;
        view.rerender(<BargeInPage />);
        expect(await screen.findByRole('button', { name: 'Apply Changes' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Restart AI Engine' })).not.toBeInTheDocument();
    });
});
