// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import MakeItYours from './MakeItYours';
import { fail, routes } from './onboarding/testRoutes';

vi.mock('axios');
vi.mock('../assistant/ModelCheck', () => ({ModelCheck: ({provider}: {provider: string}) => <p>Proposals check for {provider}</p>}));
afterEach(() => { cleanup(); vi.resetAllMocks(); });
const page = () => {
    const onTab = vi.fn(), onSetup = vi.fn();
    render(<MemoryRouter><MakeItYours onTab={onTab} onSetup={onSetup}/></MemoryRouter>);
    return {onTab, onSetup};
};

it('opens the existing tabs and pages from each checklist item', () => {
    routes({});
    const {onTab, onSetup} = page();
    fireEvent.click(screen.getByRole('button', {name: 'Teammates'}));
    fireEvent.click(screen.getByRole('button', {name: 'Add AVA to a group'}));
    fireEvent.click(screen.getByRole('button', {name: 'Alerts'}));
    expect(onTab.mock.calls).toEqual([['People'], ['Channels'], ['Alerts']]);
    expect(screen.getByRole('link', {name: 'Knowledge'})).toHaveAttribute('href', '/knowledge');
    fireEvent.click(screen.getByRole('button', {name: 'Add another chat app'}));
    expect(onSetup).toHaveBeenCalledWith(2);
});

it('shows the existing proposals check for the selected model', async () => {
    routes({'GET /api/assistant/status': {enabled: true, provider: 'openai_llm', providers: ['openai_llm']}});
    page();
    fireEvent.click(screen.getByRole('button', {name: 'Proposals check'}));
    expect(await screen.findByText('Proposals check for openai_llm')).toBeVisible();
});

it('asks for a model first when Ask AVA has none', async () => {
    routes({'GET /api/assistant/status': {enabled: false, provider: null, providers: []}});
    const {onSetup} = page();
    fireEvent.click(screen.getByRole('button', {name: 'Proposals check'}));
    fireEvent.click(await screen.findByRole('button', {name: 'Open setup'}));
    expect(onSetup).toHaveBeenCalledWith(1);
});

it('pauses group replies with one switch and reverts when the change fails', async () => {
    let attempts = 0;
    const api = routes({'PUT /api/chat/groups/pause': (body: unknown) => (++attempts === 2 ? fail(503) : body)});
    page();
    const toggle = screen.getByRole('switch', {name: 'Pause group replies'});
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toBeChecked());
    expect(api.sent('PUT', '/api/chat/groups/pause')).toEqual([{paused: true}]);
    await waitFor(() => expect(toggle).toBeEnabled());
    fireEvent.click(toggle);
    await waitFor(() => expect(api.sent('PUT', '/api/chat/groups/pause')).toHaveLength(2));
    await waitFor(() => expect(toggle).toBeChecked());
});
