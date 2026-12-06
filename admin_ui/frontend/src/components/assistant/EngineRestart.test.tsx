// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import EngineRestart from './EngineRestart';
import { routes } from '../avabot/onboarding/testRoutes';

vi.mock('axios');
beforeEach(() => { vi.useFakeTimers({shouldAdvanceTime: true}); });
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); });

it('waits for active calls, retries on request and polls until the restart is done', async () => {
    let pending = true;
    const api = routes({'POST /api/assistant/restart': {required: true, started: false, waiting_for_calls: 1, reason: 'active_calls'},
        'GET /api/assistant/restart': () => ({pending, last: {required: true, started: false, waiting_for_calls: 1, reason: 'active_calls'}})});
    render(<EngineRestart restart={{required: true, started: false, waiting_for_calls: 2, reason: 'active_calls'}}/>);
    expect(screen.getByText('Waiting for 2 calls to finish')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Retry'}));
    await waitFor(() => expect(api.sent('POST', '/api/assistant/restart')).toHaveLength(1));
    expect(await screen.findByText('Waiting for 1 call to finish')).toBeVisible();
    pending = false;
    await act(() => vi.advanceTimersByTimeAsync(5100));
    expect(await screen.findByText('AVA’s engine restarted.')).toBeVisible();
    const polls = api.sent('GET', '/api/assistant/restart').length;
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(api.sent('GET', '/api/assistant/restart')).toHaveLength(polls);
});

it('says when the engine status is unavailable and offers Retry', async () => {
    const api = routes({'POST /api/assistant/restart': {required: true, started: true, waiting_for_calls: 0}});
    render(<EngineRestart restart={{required: true, started: false, waiting_for_calls: 0, reason: 'unavailable'}}/>);
    expect(screen.getByRole('alert')).toHaveTextContent('Engine status unavailable');
    fireEvent.click(screen.getByRole('button', {name: 'Retry'}));
    expect(await screen.findByText('AVA is restarting its engine · no calls in progress.')).toBeVisible();
    expect(api.sent('POST', '/api/assistant/restart')).toEqual([{}]);
});

it('renders nothing when no restart is needed', () => {
    routes({});
    const {container} = render(<EngineRestart restart={{required: false}}/>);
    expect(container).toBeEmptyDOMElement();
});
