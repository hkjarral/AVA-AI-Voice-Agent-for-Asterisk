// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import yaml from 'js-yaml';
import BargeInPage from './BargeInPage';

type TestConfig = {
    barge_in: Record<string, unknown>;
    providers: Record<string, unknown>;
};
const state = vi.hoisted(() => ({
    disk: {} as TestConfig,
    restart: false,
    post: vi.fn(),
    refetch: vi.fn(),
}));
vi.mock('axios', () => ({ default: { post: state.post } }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock('../../hooks/useRestartRequired', () => ({
    useRestartRequired: () => ({ restartRequired: state.restart, refetch: state.refetch }),
}));
vi.mock('../../utils/configCache', () => ({
    getCachedConfig: () => ({ config: structuredClone(state.disk), yamlError: null }),
    loadConfigYaml: vi.fn(async () => ({ config: structuredClone(state.disk), yamlError: null })),
}));

const preGreeting = () => screen.getByLabelText('Pre-Greeting Input Suppress (ms)');
const save = () => screen.getByRole('button', { name: 'Save Changes' });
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

beforeEach(() => {
    vi.clearAllMocks();
    state.restart = false;
    state.disk = {
        barge_in: { enabled: true, post_tts_end_protection_ms: 250, custom_yaml_setting: 'preserve' },
        providers: { named: { type: 'google_live', enabled: true } },
    };
    state.post.mockImplementation(fakePost);
});

/** Stand in for the backend: a YAML save updates the stored config and reports its apply method. */
async function fakePost(url: string, payload?: { content: string }) {
    if (url === '/api/config/yaml') {
        state.disk = yaml.load(payload!.content) as TestConfig;
        state.restart = true;
        // A Barge-in-only change is hot reloadable, so the backend recommends hot reload.
        return { data: { recommended_apply_method: 'hot_reload' } };
    }
    return { data: { status: 'success' } };
}
afterEach(cleanup);

describe('pre-greeting input suppression', () => {
    it('displays the backend default without inserting the key on an unrelated save', async () => {
        await open();
        expect(preGreeting()).toHaveValue(2500);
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
        expect(state.post.mock.calls[0][0]).toBe('/api/config/yaml'); // save never reloads or restarts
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
        expect(save()).toBeEnabled();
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
