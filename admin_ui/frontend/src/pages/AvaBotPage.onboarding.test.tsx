// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import AvaBotPage from './AvaBotPage';
import { freshStatus, nativeStatus, routes } from '../components/avabot/onboarding/testRoutes';

vi.mock('axios');
vi.mock('../hooks/useConfirmDialog', () => ({useConfirmDialog: () => ({confirm: async () => true})}));
vi.mock('../components/avabot/onboarding/OnboardingStepper', () => ({
    default: ({initialStep, onFinish, onOpenChannels}: {initialStep?: number; onFinish: () => void; onOpenChannels: () => void}) => <div>
        <p>Guided setup from step {initialStep ?? 'saved'}</p>
        <button onClick={onFinish}>Finish setup</button><button onClick={onOpenChannels}>Open the Channels tab</button>
    </div>,
}));
vi.mock('../components/avabot/MakeItYours', () => ({
    default: ({onSetup}: {onSetup: (step: number) => void}) => <button onClick={() => onSetup(2)}>Add another chat app</button>,
}));
vi.mock('../components/avabot/BotPeople', () => ({default: () => <p>Linked operator accounts</p>}));
vi.mock('../components/chat/AssistantActivity', () => ({default: () => <p>Signed chat activity</p>}));
afterEach(() => { cleanup(); vi.resetAllMocks(); window.history.replaceState(null, '', '/'); });

const summary = (status: string) => ({connection: {channel: status === 'online' ? 'telegram' : null, status, last_report_at: null},
    today: {requests: 0, replies_delivered: 0}, lifetime: {requests: 0, replies_delivered: 0},
    approvals: {enabled: false, used_today: 0, limit: 5, undo_available: false, undo_expires_at: null}, license: {state: 'trial', expires_at: null}});
const page = (status: object, connection: string, path = '/ava-bot') => {
    routes({'GET /api/chat/bot': status, 'GET /api/ava-bot/summary': summary(connection), 'GET /api/chat/approval-settings': {enabled: false, version: 1}});
    render(<MemoryRouter initialEntries={[path]}><AvaBotPage named/></MemoryRouter>);
};

it('shows the guided setup in place of the summary cards until a channel is installed, keeping every tab', async () => {
    page(freshStatus(), 'not_installed');
    expect(await screen.findByText('Guided setup from step saved')).toBeVisible();
    expect(screen.queryByLabelText('AVA Bot overview')).toBeNull();
    expect(screen.getByRole('heading', {name: 'Trial and license'})).toBeVisible();
    for (const tab of ['Channels', 'Alerts', 'Operations', 'Profile', 'People', 'Activity', 'Reports', 'Calling'])
        expect(screen.getByRole('tab', {name: tab})).toBeEnabled();
    fireEvent.click(screen.getByRole('button', {name: 'Open the Channels tab'}));
    expect(screen.getByRole('tab', {name: 'Channels'})).toHaveAttribute('aria-selected', 'true');
});

it('keeps the connected overview once any channel has an installation', async () => {
    page(freshStatus({channels: {slack: {...nativeStatus, installation_epoch: 2}, whatsapp: nativeStatus}}), 'offline');
    expect(await screen.findByLabelText('AVA Bot overview')).toBeVisible();
    expect(screen.queryByText(/Guided setup/)).toBeNull();
});

it('reopens the guided setup at step 2 from Make it yours and returns when it finishes', async () => {
    page(freshStatus({installation_epoch: 1, enabled: true, channel_state: 'ready'}), 'online');
    fireEvent.click(await screen.findByRole('button', {name: 'Add another chat app'}));
    expect(screen.getByText('Guided setup from step 2')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Finish setup'}));
    expect(await screen.findByLabelText('AVA Bot overview')).toBeVisible();
});

it('does not guess at setup when the bot status comes from an older build', async () => {
    page({generation: 1, channel_state: 'offline', enabled: false}, 'not_installed');
    expect(await screen.findByLabelText('AVA Bot overview')).toBeVisible();
});

it('opens the Channels tab from a #channels link', async () => {
    page(freshStatus({installation_epoch: 1, enabled: true, channel_state: 'ready'}), 'online', '/ava-bot#channels');
    expect(screen.getByRole('tab', {name: 'Channels'})).toHaveAttribute('aria-selected', 'true');
    expect(await screen.findByRole('group', {name: 'WhatsApp service'})).toBeVisible();
});

it('shows the install failure and its detail on the Connection card', async () => {
    routes({'GET /api/chat/bot': freshStatus({installation_epoch: 1, enabled: true, channel_state: 'offline'}),
        'GET /api/ava-bot/summary': {...summary('offline'), connection: {channel: 'telegram', status: 'offline', last_report_at: null,
            install_error: 'failed', install_error_detail: 'Image download failed: network unreachable'}},
        'GET /api/chat/approval-settings': {enabled: false, version: 1}});
    render(<MemoryRouter initialEntries={['/ava-bot']}><AvaBotPage named/></MemoryRouter>);
    const card = (await screen.findByText('Image download failed: network unreachable')).closest('[role="alert"]')!;
    expect(card).toHaveTextContent('The chat service could not be installed.');
    expect(screen.getByLabelText('AVA Bot overview')).toContainElement(card as HTMLElement);
});
