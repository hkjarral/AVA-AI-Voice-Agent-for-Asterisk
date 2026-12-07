// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import StepDone from './StepDone';
import type { Summary } from '../../../api/avaBotOnboarding';

vi.mock('axios');
afterEach(cleanup);

const base = (agent?: Summary['agent']): Summary => ({connection: {channel: 'telegram', status: 'online'}, agent,
    license: {state: 'trial', expires_at: null}});

function show(summary: Summary, onRetryInstall = vi.fn()) {
    vi.mocked(axios.get).mockResolvedValue({data: {ok: true, enabled: false}});
    render(<StepDone channel="telegram" botName="Max" bizName="" language="en" summary={summary} onFinish={vi.fn()}
        onOpenProfile={vi.fn()} onRetryInstall={onRetryInstall}/>);
    return onRetryInstall;
}

it('shows both services when the agent is online', () => {
    show(base({status: 'online'}));
    expect(screen.getByText('AVA Bot: online')).toBeVisible();
    expect(screen.getByText('Agent: online')).toBeVisible();
    expect(screen.queryByRole('button', {name: 'Retry optional installation'})).toBeNull();
});

it('shows the agent installing without blocking Done', () => {
    show(base({status: 'installing'}));
    expect(screen.getByText('Agent: installing')).toBeVisible();
    expect(screen.getByRole('button', {name: 'Go to AVA Bot'})).toBeEnabled();
});

it('completes with the one-line explanation, the cause and retry when only the agent failed', () => {
    const retry = show(base({status: 'not_installed', install_error: 'failed',
        install_error_detail: 'AVA agent did not report ready within 90 seconds.'}));
    expect(screen.getByRole('alert')).toHaveTextContent('AVA Bot is on; the assistant upgrade did not install. AVA answers chat itself meanwhile.');
    expect(screen.getByText('AVA agent did not report ready within 90 seconds.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Retry optional installation'}));
    expect(retry).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', {name: 'Go to AVA Bot'})).toBeEnabled();
});

it('says nothing about an agent this deployment does not have', () => {
    show(base({status: 'unavailable'}));
    expect(screen.queryByText(/Agent:/)).toBeNull();
    expect(screen.queryByText(/AVA Bot:/)).toBeNull();
    show({connection: {channel: 'telegram', status: 'online'}});
    expect(screen.queryByText(/Agent:/)).toBeNull();
});
