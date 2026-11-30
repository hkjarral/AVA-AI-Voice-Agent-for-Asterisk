// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import AvaBotPage from './AvaBotPage';
import { freshStatus, nativeStatus, routes } from '../components/avabot/onboarding/testRoutes';

vi.mock('axios');
vi.mock('../hooks/useConfirmDialog', () => ({useConfirmDialog: () => ({confirm: async () => true})}));
vi.mock('../components/avabot/onboarding/OnboardingStepper', () => ({
    default: ({initialStep, onFinish, onOpenChannels, onOpenProfile, onClose}: {initialStep?: number; onFinish: () => void; onOpenChannels: () => void; onOpenProfile?: () => void; onClose?: () => void}) => {
        // The real stepper stores its progress as soon as it is shown.
        sessionStorage.setItem('ava.onboarding', JSON.stringify({step: initialStep ?? 3, channel: 'telegram'}));
        return <div>
            <p>Guided setup from step {initialStep ?? 'saved'}</p>
            <button onClick={onFinish}>Finish setup</button><button onClick={onOpenChannels}>Open the Channels tab</button>{onOpenProfile && <button onClick={onOpenProfile}>Open Profile from setup</button>}
            {onClose && <button onClick={onClose}>Close setup</button>}
        </div>;
    },
}));
vi.mock('../components/avabot/MakeItYours', () => ({
    default: ({onSetup}: {onSetup: (step: number) => void}) => <button onClick={() => onSetup(2)}>Add another chat app</button>,
}));
vi.mock('../components/avabot/BotPeople', () => ({default: () => <p>Linked operator accounts</p>}));
vi.mock('../components/chat/AssistantActivity', () => ({default: () => <p>Signed chat activity</p>}));
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); sessionStorage.clear(); window.history.replaceState(null, '', '/'); });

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
    for (const tab of ['Channels', 'Tools', 'Profile', 'People', 'Activity', 'Reports'])
        expect(screen.getByRole('tab', {name: tab})).toBeEnabled();
    fireEvent.click(screen.getByRole('button', {name: 'Open the Channels tab'}));
    expect(await screen.findByRole('tab', {name: 'Channels', selected: true})).toBeVisible();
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
    expect(await screen.findByRole('region', {name: 'Telegram connection'})).toBeVisible();
    fireEvent.click(screen.getByRole('radio', {name: 'WhatsApp'}));
    expect(await screen.findByRole('group', {name: 'WhatsApp service'})).toBeVisible();
});

it('shows the install failure and its detail on the Connection card', async () => {
    routes({'GET /api/chat/bot': freshStatus({installation_epoch: 1, enabled: true, channel_state: 'offline'}),
        'GET /api/ava-bot/summary': {...summary('offline'), connection: {channel: 'telegram', status: 'offline', last_report_at: null,
            install_error: 'failed', install_error_detail: 'Image download failed: network unreachable'}},
        'GET /api/chat/approval-settings': {enabled: false, version: 1},
        'GET /api/system/host-network?profile=ava-bot': {ok: false, fixable: true, fix_plan: [], fallback_command: 'sudo bash scripts/host-network-fix.sh',
            findings: [{code: 'docker_chains_missing', fixable: true, command: 'sudo bash scripts/host-network-fix.sh', sentence: 'Docker lost its network rules on this server.'}]}});
    render(<MemoryRouter initialEntries={['/ava-bot']}><AvaBotPage named/></MemoryRouter>);
    const card = (await screen.findByText('Image download failed: network unreachable')).closest('[role="alert"]')!;
    expect(card).toHaveTextContent('The chat service could not be installed.');
    expect(screen.getByLabelText('AVA Bot overview')).toContainElement(card as HTMLElement);
    // The detected host cause sits in the same Connection card, with its one-click fix.
    expect(await screen.findByText('Docker lost its network rules on this server.')).toBeVisible();
    expect(screen.getByRole('button', {name: 'Fix host network'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Retry optional installation'})).toBeVisible();
});

it('keeps the guided setup on screen when the bot comes online mid-flow, until it finishes', async () => {
    vi.useFakeTimers({shouldAdvanceTime: true});
    let status = freshStatus();
    routes({'GET /api/chat/bot': () => status, 'GET /api/ava-bot/summary': summary('not_installed'), 'GET /api/chat/approval-settings': {enabled: false, version: 1}});
    render(<MemoryRouter initialEntries={['/ava-bot']}><AvaBotPage named/></MemoryRouter>);
    expect(await screen.findByText('Guided setup from step saved')).toBeVisible();
    expect(screen.getByRole('button', {name: 'Close setup'})).toBeVisible();
    status = freshStatus({installation_epoch: 1, enabled: true, channel_state: 'ready'});
    await act(() => vi.advanceTimersByTimeAsync(15_100));
    expect(screen.getByText('Guided setup from step saved')).toBeVisible();
    expect(screen.queryByLabelText('AVA Bot overview')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: 'Finish setup'}));
    expect(await screen.findByLabelText('AVA Bot overview')).toBeVisible();
    expect(sessionStorage.getItem('ava.onboarding')).toBeNull();
});

it('resumes a stored flow on a connected bot and lets the operator close it', async () => {
    sessionStorage.setItem('ava.onboarding', JSON.stringify({step: 4, channel: 'telegram'}));
    page(freshStatus({installation_epoch: 1, enabled: true, channel_state: 'ready'}), 'online');
    expect(await screen.findByText('Guided setup from step saved')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Close setup'}));
    expect(await screen.findByLabelText('AVA Bot overview')).toBeVisible();
    expect(sessionStorage.getItem('ava.onboarding')).toBeNull();
});

it('shows one Telegram section on Channels as the bot generation and installation change', async () => {
    vi.useFakeTimers({shouldAdvanceTime: true});
    let status = freshStatus({generation: 1, installation_epoch: null, enabled: true, channel_state: 'connecting', telegram_token_set: true});
    routes({'GET /api/chat/bot': () => status, 'GET /api/chat/groups': [], 'GET /api/chat/approval-settings': {enabled: false, version: 1}});
    render(<MemoryRouter initialEntries={['/ava-bot#channels']}><AvaBotPage named/></MemoryRouter>);
    await screen.findByRole('region', {name: 'Telegram connection'});
    for (const [generation, installation_epoch, channel_state] of [[1, 1, 'ready'], [2, 1, 'ready'], [2, 2, 'ready'], [3, 2, 'connecting'], [3, 3, 'ready']] as const) {
        status = {...status, generation, installation_epoch, channel_state};
        await act(() => vi.advanceTimersByTimeAsync(15_100));
        expect(screen.getAllByRole('region', {name: 'Telegram connection'})).toHaveLength(1);
    }
    const section = screen.getByRole('region', {name: 'Telegram connection'});
    expect(within(section).getByRole('status')).toHaveTextContent('Telegram is ready');
    expect(within(section).queryByText(/Wait for Telegram to show ready/)).toBeNull();
});

it('lets the operator close the first setup for this visit', async () => {
    page(freshStatus(), 'not_installed');
    fireEvent.click(await screen.findByRole('button', {name: 'Close setup'}));
    expect(await screen.findByLabelText('AVA Bot overview')).toBeVisible();
    expect(sessionStorage.getItem('ava.onboarding')).toBeNull();
});

it('opens Profile from the setup and resumes the stored step on Overview', async () => {
    page(freshStatus({installation_epoch: 1, enabled: true, channel_state: 'ready'}), 'online');
    fireEvent.click(await screen.findByRole('button', {name: 'Add another chat app'}));
    expect(screen.getByText('Guided setup from step 2')).toBeVisible();
    sessionStorage.setItem('ava.onboarding', JSON.stringify({step: 4, channel: 'telegram'}));
    fireEvent.click(screen.getByRole('button', {name: 'Open Profile from setup'}));
    expect(await screen.findByRole('tab', {name: 'Profile', selected: true})).toBeVisible();
    fireEvent.click(screen.getByRole('tab', {name: 'Overview'}));
    expect(await screen.findByText('Guided setup from step saved')).toBeVisible();
});
