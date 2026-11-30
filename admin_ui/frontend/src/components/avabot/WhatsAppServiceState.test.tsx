// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import WhatsAppServiceState from './WhatsAppServiceState';
import { fail, routes } from './onboarding/testRoutes';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it('shows the service state and starts it from the Channels tab', async () => {
    const api = routes({'GET /api/chat/bot/channels/whatsapp/service': {state: 'absent', instance: null, error: null},
        'POST /api/chat/bot/channels/whatsapp/service': {state: 'starting'}});
    render(<WhatsAppServiceState/>);
    fireEvent.click(await screen.findByRole('button', {name: 'Start WhatsApp service'}));
    await waitFor(() => expect(api.sent('POST', '/api/chat/bot/channels/whatsapp/service')).toEqual([{action: 'start'}]));
});

it('names the Docker problem in plain words', async () => {
    routes({'GET /api/chat/bot/channels/whatsapp/service': {state: 'failed', error: 'docker_unavailable'}});
    render(<WhatsAppServiceState/>);
    expect(await screen.findByRole('alert')).toHaveTextContent('Ask the person who runs this server to start Docker.');
});

it('tolerates an older server without the service route', async () => {
    routes({});
    render(<WhatsAppServiceState/>);
    expect(await screen.findByText(/WhatsApp service · Checking…/)).toBeVisible();
});

it('stays hidden on a server without the guided WhatsApp service', async () => {
    const api = routes({'GET /api/chat/bot/channels/whatsapp/service': fail(404)});
    const {container} = render(<WhatsAppServiceState/>);
    await waitFor(() => expect(api.sent('GET', '/api/chat/bot/channels/whatsapp/service')).toHaveLength(1));
    await waitFor(() => expect(container).toBeEmptyDOMElement());
});
