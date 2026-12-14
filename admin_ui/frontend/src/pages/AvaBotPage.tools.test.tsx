// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import AvaBotPage from './AvaBotPage';
import { freshStatus, nativeStatus, routes } from '../components/avabot/onboarding/testRoutes';

vi.mock('axios');
vi.mock('../hooks/useConfirmDialog', () => ({useConfirmDialog: () => ({confirm: async () => true})}));
vi.mock('../components/avabot/onboarding/OnboardingStepper', () => ({
    default: ({initialStep}: {initialStep?: number}) => <p>Guided setup from step {initialStep ?? 'saved'}</p>,
}));
vi.mock('../components/avabot/BotPeople', () => ({default: () => <p>Linked operator accounts</p>}));
vi.mock('../components/chat/AssistantActivity', () => ({default: () => <p>Signed chat activity</p>}));
vi.mock('../components/avabot/ReportsPanel', () => ({default: () => <p>My report schedules</p>}));
afterEach(() => { cleanup(); vi.resetAllMocks(); sessionStorage.clear(); window.history.replaceState(null, '', '/'); });

const action = (name: string, title: string, family: string, extra = {}) => ({name, title, family, risk: 'Risk of ' + title + '.',
    approve_capability: 'config.approve', enabled: false, version: 1, editable: true, used_today: 0, daily_ceiling: 5, ...extra});
const actions = {master: {enabled: true, version: 1}, actions: [
    action('proposal.apply', 'Apply a proposed change', 'proposal', {enabled: true, used_today: 1}),
    action('proposal.undo', 'Undo your own applied change', 'proposal', {editable: false, enabled: true, daily_ceiling: null}),
    action('call.place', 'Place an outbound call', 'call', {approve_capability: 'outbound.call'}),
    action('engine.switch', 'Switch to configured backup engine', 'engine'),
]};
const thresholds = {line_hold: 60, offline_hold: 60, recovery_hold: 60, failure_count: 3, failure_window: 300, wait_hold: 60, volume_min: 10, volume_ratio: 3, baseline_samples: 7, repeat_count: 5, repeat_window: 600};
const alerts = {version: 1, registration_reads: true, daily_time: '09:00', daily_timezone: 'America/Phoenix', selected_extensions: [], eligible_extensions: [], extensions_available: true, thresholds,
    enabled: {phone_line_down: true, agent_failing: true, daily_all_is_well: true},
    kinds: [{id: 'phone_line_down', label: 'Phone line down', available: true, guidance: 'Warns when a working trunk stops registering.'},
        {id: 'agent_failing', label: 'Calls failing', available: true, guidance: 'Three failed calls in five minutes.'},
        {id: 'daily_all_is_well', label: 'Daily checks passed', available: true, guidance: 'Sent only when nothing else was reported.'}]};
const trunks = {version: 1, coverage: 'known', reason: null, lines: [{id: 'a'.repeat(24), name: 'Main trunk', default_name: 'trunk-main', custom_name: true, status: 'registered'}]};
const calling = {settings: {id: 1, timezone: 'UTC', window_start: '09:00', window_end: '17:00', daily_cap: 5, ring_timeout_seconds: 25, connected_cap_seconds: 180, version: 1, outbound_agent_slug: null},
    suppressed: [], accounts: [{id: 'one', name: 'Operator', daily_cap: 3}]};
const draftId = 'c'.repeat(32);
const draft = {job_id: draftId, version: 2, content_hash: 'd'.repeat(64), number: '15550100', recipient: 'Casey', prompt: 'Prefilled call instructions',
    greeting: 'Hello', message: 'Prefilled message', fixed_boundary: 'Boundary', prompt_source: 'operator', agent_slug: 'outbound', tools: ['hangup_call'],
    authored_by: {id: 'owner', name: 'Requesting operator'}, created: Math.floor(Date.now() / 1000), expires: Math.floor(Date.now() / 1000) + 1800};
const connected = freshStatus({installation_epoch: 1, enabled: true, channel_state: 'ready', telegram_username: 'ava_test_bot', telegram_token_set: true,
    telegram_name_sync: 'failed', telegram_name_sync_error: 'setMyName: 400 Bad Request: name is too long',
    channels: {slack: {...nativeStatus, enabled: true, channel_state: 'connecting'}, whatsapp: nativeStatus}});

const linkedChat = {id: 'e'.repeat(32), channel: 'telegram'};
function page(path: string, capabilities: string[] = ['config.read', 'config.approve'], links: unknown[] = [linkedChat]) {
    const api = routes({'GET /api/chat/bot': connected, 'GET /api/chat/approval-settings': {enabled: true, version: 4}, 'GET /api/chat/actions': actions,
        'GET /api/chat/alert-settings': alerts, 'GET /api/chat/phone-lines': trunks, 'GET /api/chat/calling': calling, 'GET /api/chat/calling/attempts': {attempts: []},
        ['GET /api/chat/calling/drafts/' + draftId]: draft, 'GET /api/chat/groups': [], 'GET /api/chat/me/links': links,
        'PUT /api/chat/me/feed': {level: 'missed_failed', digest_at: '18:00'},
        'GET /api/frogman/settings': {version: 1, enabled: true, origin: 'https://pbx.example.invalid', token_set: true, trusted_ca_set: false},
        'GET /api/chat/actions/backups': {default: null, overrides: {}, version: 1, engines: ['backup'], agents: ['desk'], switch_revisions: []}});
    render(<MemoryRouter initialEntries={[path]}><AvaBotPage named capabilities={capabilities}/></MemoryRouter>);
    return api;
}
const selected = (tab: string) => expect(screen.getByRole('tab', {name: tab})).toHaveAttribute('aria-selected', 'true');
const chip = (name: string) => expect(screen.getByRole('radio', {name})).toHaveAttribute('aria-checked', 'true');

it('has seven tabs in the approved order', () => {
    page('/ava-bot');
    expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual(['Overview', 'Channels', 'Tools', 'Profile', 'People', 'Activity', 'Reports']);
});

it.each([
    ['#channels', 'Channels', null, null],
    ['#profile', 'Profile', null, null],
    ['#operations', 'Tools', 'Actions', null],
    ['#frogman', 'Tools', 'Actions', 'Full FreePBX control'],
    ['#alerts', 'Tools', 'Alerts', null],
    ['#phone-lines', 'Tools', 'Alerts', null],
    ['#calling', 'Tools', 'Actions', 'Make calls'],
])('lands an old %s link on %s / %s', async (hash, tab, tool, drawer) => {
    window.history.replaceState(null, '', '/ava-bot' + hash);
    page('/ava-bot' + hash);
    selected(tab);
    if (tool) chip(tool);
    if (drawer) expect(await screen.findByRole('dialog', {name: drawer})).toBeVisible();
    else expect(screen.queryByRole('dialog')).toBeNull();
});

it('opens the Make calls drawer from a ?draft link with the draft prefilled', async () => {
    window.history.replaceState(null, '', '/ava-bot?draft=' + draftId);
    page('/ava-bot?draft=' + draftId);
    selected('Tools');
    const drawer = screen.getByRole('dialog', {name: 'Make calls'});
    expect(await within(drawer).findByText('Prefilled call instructions')).toBeVisible();
    expect(within(drawer).getByText('Requesting operator')).toBeVisible();
    expect(await within(drawer).findByRole('heading', {name: 'When and how'})).toBeVisible();
});

it('shows one channel per chip with its own settings, groups and status dot', async () => {
    page('/ava-bot#channels');
    expect(await screen.findByRole('region', {name: 'Telegram connection'})).toBeVisible();
    expect(screen.getByRole('region', {name: 'Allowed Telegram groups'})).toBeVisible();
    expect(screen.getByRole('region', {name: 'Telegram name sync'})).toHaveTextContent('Last sync failed · setMyName: 400 Bad Request: name is too long');
    expect(screen.getByRole('button', {name: 'Add it by ID'})).toBeVisible();
    expect(screen.getByRole('radio', {name: 'Telegram'}).querySelector('i')).toHaveClass('bg-success');
    expect(screen.getByRole('radio', {name: 'Slack'}).querySelector('i')).toHaveClass('bg-warning');
    expect(screen.getByRole('radio', {name: 'WhatsApp'}).querySelector('i')).toHaveClass('bg-muted-foreground/40');
    fireEvent.click(screen.getByRole('radio', {name: 'Slack'}));
    expect(screen.getByRole('region', {name: 'Slack connection'})).toBeVisible();
    expect(screen.queryByRole('region', {name: 'Telegram connection'})).toBeNull();
    expect(screen.queryByRole('region', {name: 'WhatsApp connection'})).toBeNull();
    fireEvent.click(screen.getByRole('radio', {name: 'WhatsApp'}));
    expect(screen.getByRole('region', {name: 'WhatsApp connection'})).toBeVisible();
    expect(await screen.findByRole('group', {name: 'WhatsApp service'})).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: '+ Add a chat app'}));
    expect(await screen.findByText('Guided setup from step 2')).toBeVisible();
    selected('Overview');
});

it('lists Your call cards, each alert kind and the Trunks table under Tools → Alerts', async () => {
    const api = page('/ava-bot#alerts');
    expect(await screen.findByRole('heading', {name: 'What AVA tells you'})).toBeVisible();
    expect(screen.getByText('Alerts go to every linked admin’s direct chat. Groups get them only when allowed.')).toBeVisible();
    await screen.findByRole('switch', {name: 'Trunk down'});
    const order = Array.from(document.querySelectorAll('[data-tool-row], [role="switch"]')).map(node => node.getAttribute('data-tool-row') ?? node.getAttribute('aria-label'));
    expect(order.slice(0, 4)).toEqual(['Your call cards', 'Trunk down', 'Calls failing', 'Daily checks passed']);
    expect(screen.getByLabelText('Daily check time')).toHaveValue('09:00');
    const level = await screen.findByLabelText('Call cards in Telegram');
    expect(level).toHaveValue('');
    expect(within(level).getByRole('option', {name: 'Keep the current level'})).toBeInTheDocument();
    fireEvent.change(level, {target: {value: 'missed_failed'}});
    await waitFor(() => expect(api.sent('PUT', '/api/chat/me/feed')).toEqual([{channel: 'telegram', level: 'missed_failed'}]));
    expect(await screen.findByText('Digest 18:00')).toBeVisible();
    const table = await screen.findByRole('table');
    expect(within(table).getAllByRole('columnheader').map(cell => cell.textContent)).toEqual(['Trunk', 'Name', 'State']);
    expect(within(table).getByText('trunk-main')).toBeVisible();
    expect(screen.getByRole('switch', {name: 'Check outgoing trunks'})).toBeChecked();
    expect(screen.getByRole('heading', {name: 'Trunks'})).toBeVisible();
    expect(document.body).not.toHaveTextContent(/phone line/i);
});

it('shows the FreePBX row with its connection badge and opens the three drawer sections when permitted', async () => {
    page('/ava-bot#operations', ['config.read', 'config.approve', 'calls.content']);
    expect(await screen.findByText('Checks on')).toBeVisible();
    const configure = screen.getByRole('button', {name: 'Configure Full FreePBX control'});
    configure.focus();
    fireEvent.click(configure);
    const drawer = await screen.findByRole('dialog', {name: 'Full FreePBX control'});
    for (const name of ['1 · Connect', '2 · What AVA may read', '3 · Changes AVA may propose']) expect(within(drawer).getByRole('heading', {name})).toBeVisible();
    fireEvent.click(within(drawer).getAllByRole('button', {name: 'Close'}).slice(-1)[0]);
    // The drawer leaves the DOM before the Modal effect restores focus.
    await waitFor(() => {
        expect(screen.queryByRole('dialog')).toBeNull();
        expect(configure).toHaveFocus();
    });
});

it('keeps every control from the old Overview, Alerts, Operations and Calling tabs reachable', async () => {
    page('/ava-bot#operations', ['config.read', 'config.approve', 'calls.content']);
    // Operations: master switch, action switches, refresh, Asterisk checks, backup engines.
    expect(await screen.findByRole('switch', {name: 'All chat actions'})).toBeVisible();
    for (const name of ['Apply a proposed change', 'Undo your own applied change', 'Place an outbound call', 'Switch to configured backup engine'])
        expect(screen.getByRole('switch', {name})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Refresh actions'})).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Configure Switch engines'}));
    for (const name of ['Save backup engines', 'Refresh backup engines', 'Check engine backup']) expect(await screen.findByRole('button', {name})).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Configure Check trunks and the PBX'}));
    expect(await screen.findByRole('region', {name: 'Asterisk status checks'})).toBeVisible();
    // Overview chat approval controls now live on the Apply row.
    fireEvent.click(screen.getByRole('button', {name: 'Configure Apply proposed changes'}));
    expect(await screen.findByRole('button', {name: 'Turn off chat approval'})).toBeVisible();
    // Calling: every field, the save bar and the do-not-call list.
    fireEvent.click(screen.getByRole('button', {name: 'Configure Make calls'}));
    const calls = await screen.findByRole('dialog', {name: 'Make calls'});
    for (const label of ['Outbound agent', 'Time zone', 'Calling hours start', 'Calling hours end', 'Default daily cap', 'Ring timeout (seconds)', 'Connected-call limit (seconds)', 'Operator daily cap', 'Phone number'])
        expect(await within(calls).findByLabelText(label)).toBeVisible();
    for (const name of ['Add to do-not-call', 'Remove from do-not-call', 'Refresh Calling', 'Save Changes']) expect(within(calls).getByRole('button', {name})).toBeVisible();
    fireEvent.click(within(calls).getAllByRole('button', {name: 'Close'}).slice(-1)[0]);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    // Alerts: kinds, daily time, extensions, thresholds, trunk check, trunk names and refresh.
    fireEvent.click(screen.getByRole('radio', {name: 'Alerts'}));
    expect(await screen.findByRole('switch', {name: 'Check outgoing trunks'})).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Configure Thresholds'}));
    expect(screen.getByLabelText('Trunk outage hold (seconds)')).toBeVisible();
    for (const name of ['Refresh alerts', 'Refresh trunks', 'Use default name (trunk-main)']) expect(screen.getByRole('button', {name})).toBeVisible();
    expect(screen.getByRole('textbox', {name: 'Name this trunk — Main trunk'})).toBeVisible();
    // Overview: cards, Make it yours, licence form and links.
    fireEvent.click(screen.getByRole('tab', {name: 'Overview'}));
    expect(await screen.findByRole('switch', {name: 'Pause group replies'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Save license key'})).toBeVisible();
    expect(screen.getByRole('link', {name: 'Enter a license key'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Change under Tools →'})).toBeVisible();
});

it('preselects the saved call-card level and shows quiet hours and digest time read-only when links report them', async () => {
    page('/ava-bot#alerts', ['config.read'], [{...linkedChat, feed: {level: 'digest_only', quiet_start: '22:00', quiet_end: '06:00', digest_at: '18:00'}}]);
    const level = await screen.findByLabelText('Call cards in Telegram');
    await waitFor(() => expect(level).toHaveValue('digest_only'));
    expect(within(level).queryByRole('option', {name: 'Keep the current level'})).toBeNull();
    expect(screen.getByText('Quiet 22:00–06:00 · Digest 18:00')).toBeVisible();
    expect(screen.queryByRole('textbox', {name: /quiet|digest/i})).toBeNull();
    expect(screen.getByText('To change quiet hours or digest time, send /feed in your chat.')).toBeVisible();
});

it('offers the answered switch and card field chips under Your call cards and saves them for each linked chat', async () => {
    const fields = ['time', 'caller_number', 'caller_name', 'agent', 'duration', 'transfer_destination', 'outcome', 'summary', 'tool_warning', 'recording_link'];
    const feed = {level: 'every_call', quiet_start: null, quiet_end: null, digest_at: '18:00', announce_answered: true, card_fields: fields, separate_live_messages: false};
    const api = page('/ava-bot#alerts', ['config.read'], [{...linkedChat, feed}, {id: 'f'.repeat(32), channel: 'whatsapp', feed}]);
    const answered = await screen.findByRole('switch', {name: 'Tell me when a call is answered'});
    expect(answered).toBeChecked();
    expect(screen.getByRole('switch', {name: 'Separate WhatsApp messages'})).not.toBeChecked();
    expect(screen.getByRole('button', {name: 'About answered calls'})).toBeInTheDocument();
    const chips = within(screen.getByRole('group', {name: 'Card fields'}));
    expect(chips.getAllByRole('button').map(chip => chip.textContent)).toEqual(['Time', 'Caller number', 'Caller name', 'Called number', 'Agent',
        'Duration', 'Transfer destination', 'Outcome', 'Summary', 'Tool warning', 'Recording link']);
    expect(chips.getByRole('button', {name: 'Called number'})).toHaveAttribute('aria-pressed', 'false');
    expect(chips.getByRole('button', {name: 'Summary'})).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(answered);
    await waitFor(() => expect(api.sent('PUT', '/api/chat/me/feed')).toEqual([
        {channel: 'telegram', announce_answered: false}, {channel: 'whatsapp', announce_answered: false}]));
    fireEvent.click(chips.getByRole('button', {name: 'Summary'}));
    await waitFor(() => expect(api.sent('PUT', '/api/chat/me/feed').slice(2)).toEqual([
        {channel: 'telegram', card_fields: fields.filter(field => field !== 'summary')},
        {channel: 'whatsapp', card_fields: fields.filter(field => field !== 'summary')}]));
    expect(screen.getByLabelText('Call cards in Telegram')).toBeVisible();  // Every existing control stays.
});

it('hides the new call card options when Core does not report them', async () => {
    page('/ava-bot#alerts', ['config.read'], [{...linkedChat, feed: {level: 'every_call', quiet_start: null, quiet_end: null, digest_at: '18:00'}}]);
    await screen.findByLabelText('Call cards in Telegram');
    expect(screen.queryByRole('switch', {name: 'Tell me when a call is answered'})).toBeNull();
    expect(screen.queryByRole('group', {name: 'Card fields'})).toBeNull();
});
