// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import OnboardingStepper from './OnboardingStepper';
import { STORAGE_KEY } from './useOnboardingState';
import { fail, freshStatus, nativeStatus, routes, type FakeStatus, type Table } from './testRoutes';

vi.mock('axios');
const TOKEN = '123456789:synthetic_token_for_testing_only';
const now = () => Math.floor(Date.now() / 1000);
const WELCOME = 'Hi Sam, I’m Max. I look after the phones for Tahoe Tram.\nNo calls yet today, I’m listening.\n'
    + 'I’ll send you a short note when a call ends. Say /feed to change that, or privacy to see what I keep.\n'
    + 'What would you like to know first? Calls, trunks, settings, anything in your own words.';
const profile = {profile: {bot_name: '', business_name: '', description: '', hours: '', time_zone: '', escalation_contact: '', escalation_method: '', tone: '', language: ''},
    version: 'a'.repeat(64), templates: {}};
const alerts = {version: 3, enabled: {line_down: false, calls_failing: false, daily_all_is_well: false}, daily_time: null, registration_reads: false,
    selected_extensions: [], thresholds: {}, kinds: [{id: 'line_down', available: true}, {id: 'calls_failing', available: true}]};
const summary = (status = 'not_installed', install_error: string | null = null) =>
    ({connection: {channel: null, status, install_error, last_report_at: null}, license: {state: 'trial', expires_at: '2026-12-29T00:00:00Z'}});

let bot: FakeStatus;
let links: {id: string; channel: string}[];
function base(extra: Table = {}) {
    bot = freshStatus();
    links = [];
    return routes({
        'GET /api/assistant/status': {enabled: false, provider: 'openai_llm', providers: ['openai_llm'], model: null, model_override: false},
        'GET /api/assistant/models': {provider: 'openai_llm', source: 'vendor', error: null,
            models: [{id: 'gpt-6-luna', note: 'Good default. Fast, tools reliable.', tools: true}, {id: 'old-model', note: '', deprecated: true}]},
        'POST /api/assistant/models/check': {ok: true, listed: true, tool_call: true, latency_ms: 812, error: null},
        'PUT /api/assistant/selection': {enabled: true, provider: 'openai_llm', model: 'gpt-6-luna', apply: {hot_reload: true, restart_required: false}},
        'GET /api/ava-bot/summary': summary(),
        'POST /api/chat/bot/retry': {status: 'started'},
        'GET /api/chat/bot': () => bot,
        'POST /api/chat/bot/telegram/check': {ok: true, name: 'Front Desk Assistant', username: 'frontdesk_bot'},
        'PUT /api/chat/bot': () => { bot = {...bot, enabled: true, generation: 2, telegram_token_set: true, channel_state: 'ready', installation_epoch: 1, telegram_username: 'frontdesk_bot'}; return bot; },
        'GET /api/chat/business-profile': profile,
        'PUT /api/chat/business-profile': (body: unknown) => ({...profile, profile: (body as {profile: unknown}).profile}),
        'POST /api/chat/me/codes': () => ({code: 'AVA-4K7Q', expires_at: now() + 600, expected_link_id: 'link-1', start_url: 'https://t.me/frontdesk_bot?start=avl_fixture'}),
        'GET /api/chat/links': () => links,
        'GET /api/chat/me/links': () => links,
        'GET /api/chat/me/welcome-preview': {text: WELCOME},
        'PUT /api/chat/me/feed': {level: 'every_call', digest_at: '18:00'},
        'GET /api/chat/alert-settings': alerts,
        'PUT /api/chat/alert-settings': alerts,
        'POST /api/ava-bot/onboarding': null,
        ...extra,
    });
}
/** A bot status with `channel` installed and ready. */
const installed = (channel: 'telegram' | 'slack' | 'whatsapp') => channel === 'telegram'
    ? freshStatus({enabled: true, channel_state: 'ready', installation_epoch: 1, telegram_username: 'frontdesk_bot'})
    : freshStatus({channels: {slack: nativeStatus, whatsapp: nativeStatus, [channel]: {...nativeStatus, enabled: true, channel_state: 'ready', installation_epoch: 2,
        sending_number: '15550100'}}});
const page = (props: Partial<Parameters<typeof OnboardingStepper>[0]> = {}) =>
    render(<MemoryRouter><OnboardingStepper named {...props}/></MemoryRouter>);
const tick = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
let open: ReturnType<typeof vi.spyOn>;
beforeEach(() => {
    vi.useFakeTimers({shouldAdvanceTime: true});
    sessionStorage.clear();
    open = vi.spyOn(window, 'open').mockReturnValue(null);
});
afterEach(() => { cleanup(); vi.useRealTimers(); vi.resetAllMocks(); open.mockRestore(); });

it('walks the Telegram flow from model to Done and never stores the token', async () => {
    const api = base();
    const onFinish = vi.fn();
    page({onFinish});
    expect(await screen.findByRole('button', {name: /Your OpenAI key/})).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText(/Recommended/)).toBeNull();
    expect(await screen.findByText(/Your OpenAI key: 1 model\b/)).toBeVisible();
    expect(screen.queryByRole('radio', {name: /old-model/})).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: 'Show 1 more (older and dated versions)'}));
    expect(screen.getByRole('radio', {name: /old-model.*Retired/})).toBeDisabled();
    fireEvent.click(screen.getByRole('radio', {name: /gpt-6-luna/}));
    expect(await screen.findByText(/gpt-6-luna is ready · answered in 0.8 s/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Continue'}));
    await waitFor(() => expect(api.sent('PUT', '/api/assistant/selection')).toEqual([{enabled: true, provider: 'openai_llm', model: 'gpt-6-luna'}]));

    expect(await screen.findByRole('heading', {name: 'Where should AVA reach you?'})).toBeVisible();
    expect(screen.getByText(/works while you are away/)).toBeVisible();
    await waitFor(() => expect(api.sent('POST', '/api/chat/bot/retry')).toHaveLength(1));
    fireEvent.click(screen.getByRole('button', {name: 'Continue'}));

    expect(await screen.findByRole('heading', {name: 'Create your Telegram bot'})).toBeVisible();
    expect(screen.getByRole('link', {name: 'Open BotFather'})).toHaveAttribute('href', 'https://t.me/BotFather');
    const input = screen.getByLabelText('Bot token');
    fireEvent.change(input, {target: {value: TOKEN}});
    fireEvent.blur(input);
    expect(await screen.findByText('@frontdesk_bot is yours.')).toBeVisible();
    expect(api.sent('POST', '/api/chat/bot/telegram/check')).toEqual([{token: TOKEN}]);
    fireEvent.click(screen.getByRole('button', {name: 'Connect'}));
    // Ready while step 3 is open: the flow moves on to linking by itself.
    fireEvent.change(await screen.findByLabelText('Assistant’s name'), {target: {value: 'Max'}});
    expect(api.sent('PUT', '/api/chat/bot')).toEqual([{expected: 1, enabled: true, telegram_token: TOKEN}]);
    expect(sessionStorage.getItem(STORAGE_KEY)).not.toContain(TOKEN);
    fireEvent.change(screen.getByLabelText('Your business'), {target: {value: 'Tahoe Tram'}});
    const openLink = await screen.findByRole('link', {name: 'Open in Telegram'});
    expect(openLink).toHaveAttribute('href', 'https://t.me/frontdesk_bot?start=avl_fixture');
    fireEvent.click(openLink);
    await waitFor(() => expect(api.sent('PUT', '/api/chat/business-profile').slice(-1)[0]).toMatchObject({expected: 'a'.repeat(64), profile: {bot_name: 'Max', business_name: 'Tahoe Tram'}}));
    expect(screen.getByText('Continue unlocks after you press Start in Telegram.')).toBeVisible();
    links = [{id: 'link-1', channel: 'telegram'}];
    await tick(2100);
    const welcome = await screen.findByText(/^Hi Sam, I’m Max\. I look after the phones for Tahoe Tram\./);
    expect(welcome).toBeVisible();
    // The intro's lines stay lines: the preview keeps the newlines and renders them.
    expect(welcome.textContent).toBe(WELCOME);
    expect(welcome).toHaveClass('whitespace-pre-line');
    fireEvent.click(screen.getByRole('button', {name: 'Continue'}));

    expect(await screen.findByRole('heading', {name: 'Max is live'})).toBeVisible();
    expect(screen.getByText(/Trial running · ends/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Go to AVA Bot'}));
    await waitFor(() => expect(onFinish).toHaveBeenCalled());
    expect(api.sent('PUT', '/api/chat/me/feed')).toEqual([{channel: 'telegram', level: 'every_call'}]);
    expect(api.sent('PUT', '/api/chat/alert-settings')[0]).toMatchObject({expected: 3, daily_time: '09:00',
        enabled: {line_down: true, calls_failing: true, daily_all_is_well: true}});
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    const outcomes = api.sent('POST', '/api/ava-bot/onboarding');
    expect(outcomes).toContainEqual({step: 1, outcome: 'entered', channel: null});
    expect(outcomes).toContainEqual({step: 5, outcome: 'completed', channel: 'telegram'});
}, 15_000);

it('restores step and choices after a reload and ignores anything else in storage', async () => {
    base({'GET /api/chat/bot/channels/slack/manifest': {manifest: {display_information: {name: 'Max'}}, display_name: 'Max'}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'slack', wamode: 'own', botName: 'Max', bizName: 'Tahoe', app_token: 'xapp-leak'}));
    page();
    expect(await screen.findByRole('heading', {name: 'Add AVA to your Slack workspace'})).toBeVisible();
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY)!)).toEqual({step: 3, channel: 'slack', wamode: 'own', botName: 'Max', bizName: 'Tahoe', language: ''}));
});

it('connects Slack with two tokens and opens the app from the derived IDs', async () => {
    const api = base({
        'GET /api/chat/bot/channels/slack/manifest': {manifest: {display_information: {name: 'AVA'}}, display_name: 'AVA'},
        'PUT /api/chat/bot/channels/slack': () => {
            bot = {...bot, channels: {...bot.channels, slack: {...nativeStatus, enabled: true, generation: 5, channel_state: 'ready', installation_epoch: 2,
                derived: {team_id: 'T01', app_id: 'A01'}, identity: 'derived'}}};
            return null;
        },
    });
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'slack', bizName: 'Tahoe Tram'}));
    page();
    await screen.findByRole('heading', {name: 'Add AVA to your Slack workspace'});
    await waitFor(() => expect(screen.getByRole('button', {name: 'Copy manifest'})).toBeEnabled());
    fireEvent.change(screen.getByLabelText('App-level token'), {target: {value: 'xoxb-wrong-place'}});
    expect(screen.getByText(/starts with xapp-/)).toBeVisible();
    fireEvent.change(screen.getByLabelText('App-level token'), {target: {value: 'xapp-1-fixture'}});
    fireEvent.change(screen.getByLabelText('Bot token'), {target: {value: 'xoxb-fixture'}});
    fireEvent.click(screen.getByRole('button', {name: 'Connect'}));
    expect(await screen.findByRole('link', {name: 'Open AVA in Slack'})).toHaveAttribute('href', 'slack://app?team=T01&id=A01');
    expect(api.sent('PUT', '/api/chat/bot/channels/slack')).toEqual([{expected: 4, enabled: true, app_token: 'xapp-1-fixture', bot_token: 'xoxb-fixture'}]);
    expect(await screen.findByText('Continue unlocks after you send the code in AVA’s Messages tab.')).toBeVisible();
});

it.each([
    [{identity: 'mismatch'}, /belong to different apps/, 'Try again'],
    [{last_error: 'slack_required_scopes_unavailable'}, /missing permissions.*Reinstall the app from the manifest/, 'Copy manifest'],
])('explains a Slack problem in one line with a recovery action %#', async (problem, line, action) => {
    base({'GET /api/chat/bot/channels/slack/manifest': {manifest: {}}});
    bot = freshStatus({channels: {slack: {...nativeStatus, enabled: true, channel_state: 'degraded', ...problem}, whatsapp: nativeStatus}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'slack'}));
    page();
    const alert = await screen.findByText(line);
    expect(alert.closest('[role="alert"]')).toContainElement(screen.getAllByRole('button', {name: action}).slice(-1)[0]);
});

it.each([['dedicated', false, 'Open chat'], ['own', true, 'Open your own chat']] as const)(
    'starts the WhatsApp service, pairs the %s number and links through wa.me', async (wamode, self_mode, button) => {
        let service = {state: 'absent'};
        const api = base({
            'GET /api/chat/bot/channels/whatsapp/service': () => service,
            'POST /api/chat/bot/channels/whatsapp/service': () => { service = {state: 'starting'}; return service; },
            'PUT /api/chat/bot/channels/whatsapp': () => {
                bot = {...bot, channels: {...bot.channels, whatsapp: {...nativeStatus, enabled: true, mode: 'WHATSAPP-BAILEYS', risk_acknowledged: true,
                    self_mode, sending_number: '15550100', channel_state: 'awaiting_connection'}}};
                return null;
            },
            'GET /api/chat/bot/channels/whatsapp/qr': null,
        });
        sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'whatsapp', wamode, botName: 'Max', bizName: 'Tahoe Tram'}));
        page();
        expect(await screen.findByRole('heading', {name: 'Connect WhatsApp'})).toBeVisible();
        const cards = screen.getAllByRole('button', {pressed: false}).concat(screen.getAllByRole('button', {pressed: true})).map(card => card.textContent);
        expect(cards.join('|')).toMatch(/dedicated number.*|.*own number|.*Business Cloud/i);
        const numberStep = screen.getByText(/^1 · The number AVA will/).closest('li')!;
        expect(within(numberStep).getByText(wamode === 'own' ? /may restrict the account, even at low volume/ : /may restrict the number/)).toBeVisible();
        fireEvent.change(screen.getByLabelText('Phone number'), {target: {value: '+1 555 0100'}});
        const start = screen.getByRole('button', {name: 'Start WhatsApp'});
        expect(start).toBeDisabled();
        fireEvent.click(screen.getByRole('checkbox', {name: 'I understand the WhatsApp risk'}));
        fireEvent.click(start);
        expect(await screen.findByText(/Starting the WhatsApp service/)).toBeVisible();
        service = {state: 'running'};
        await tick(3100);
        await waitFor(() => expect(api.sent('PUT', '/api/chat/bot/channels/whatsapp')).toEqual([{expected: 4, enabled: true, mode: 'WHATSAPP-BAILEYS',
            sending_number: '15550100', risk_acknowledged: true, self_mode}]));
        expect(await screen.findByRole('button', {name: 'Show pairing image'})).toBeVisible();
        bot = {...bot, channels: {...bot.channels, whatsapp: {...bot.channels.whatsapp, channel_state: 'ready', installation_epoch: 3}}};
        await tick(3100);
        expect(await screen.findByRole('link', {name: button})).toHaveAttribute('href', 'https://wa.me/15550100?text=AVA-4K7Q');
    }, 15_000);

it('sends Business Cloud to the Channels tab instead of the guided steps', async () => {
    base({'GET /api/chat/bot/channels/whatsapp/service': {state: 'absent'}});
    const onOpenChannels = vi.fn();
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'whatsapp', wamode: 'cloud'}));
    page({onOpenChannels});
    fireEvent.click(await screen.findByRole('button', {name: 'Open the Channels tab'}));
    expect(onOpenChannels).toHaveBeenCalled();
    expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
});

it('tells the operator to start Docker when the WhatsApp service cannot run', async () => {
    const api = base({'GET /api/chat/bot/channels/whatsapp/service': {state: 'failed', error: 'docker_unavailable'},
        'POST /api/chat/bot/channels/whatsapp/service': {state: 'starting'}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'whatsapp'}));
    page();
    expect(await screen.findByText('Ask the person who runs this server to start Docker.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Try again'}));
    await waitFor(() => expect(api.sent('POST', '/api/chat/bot/channels/whatsapp/service')).toEqual([{action: 'start'}]));
});

it('rejects a bad Telegram token in one line and clears it for another try', async () => {
    base({'POST /api/chat/bot/telegram/check': {ok: false, error: 'rejected'}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'telegram'}));
    page();
    const input = await screen.findByLabelText('Bot token');
    fireEvent.change(input, {target: {value: TOKEN}});
    fireEvent.blur(input);
    expect(await screen.findByText(/Telegram did not accept this token/)).toBeVisible();
    expect(screen.getByRole('button', {name: 'Connect'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button', {name: 'Try again'}));
    expect(screen.getByLabelText('Bot token')).toHaveValue('');
});

it('offers Retry and the optional installation when Telegram is still connecting after 90 s', async () => {
    const api = base({'PUT /api/chat/bot': (body: unknown) => {
        bot = {...bot, enabled: true, generation: 2, channel_state: (body as {reconnect?: boolean}).reconnect ? 'connecting' : 'offline'};
        return bot;
    }});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'telegram'}));
    page();
    fireEvent.change(await screen.findByLabelText('Bot token'), {target: {value: TOKEN}});
    fireEvent.click(screen.getByRole('button', {name: 'Connect'}));
    expect(await screen.findByText('Connecting…')).toBeVisible();
    await tick(91_000);
    expect(await screen.findByText('Still connecting.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Retry optional installation'}));
    await waitFor(() => expect(api.sent('POST', '/api/chat/bot/retry').length).toBeGreaterThan(0));
    fireEvent.click(screen.getByRole('button', {name: 'Retry'}));
    await waitFor(() => expect(api.sent('PUT', '/api/chat/bot')).toContainEqual({expected: 2, reconnect: true}));
});

it.each([
    ['disabled', /turned off on this server \(AVA_BOT_ENABLED\)/, 'Check again', 'GET /api/ava-bot/summary'],
    ['failed', /could not be installed/, 'Try again', 'POST /api/chat/bot/retry'],
] as const)('explains an install that is %s and offers recovery', async (install_error, line, action, call) => {
    const api = base({'GET /api/ava-bot/summary': summary('not_installed', install_error)});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 2}));
    page();
    expect(await screen.findByText(line)).toBeVisible();
    expect(api.sent('POST', '/api/chat/bot/retry')).toHaveLength(0);
    const [method, url] = call.split(' ');
    const before = api.sent(method, url).length;
    fireEvent.click(screen.getByRole('button', {name: action}));
    await waitFor(() => expect(api.sent(method, url).length).toBeGreaterThan(before));
    if (install_error === 'disabled') expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
});

it('shows the preparing line on step 3 while the chat service installs, polling the summary every 5 s', async () => {
    const api = base({'GET /api/ava-bot/summary': summary('installing')});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'telegram'}));
    page();
    expect(await screen.findByText('Preparing the chat service…')).toBeVisible();
    const before = api.sent('GET', '/api/ava-bot/summary').length;
    await tick(5100);
    expect(api.sent('GET', '/api/ava-bot/summary').length).toBeGreaterThan(before);
});

it('asks a recovery sign-in to use a named account before issuing any code', async () => {
    const api = base();
    bot = installed('telegram');
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'telegram'}));
    page({named: false});
    expect(await screen.findByText(/Linking needs your named AVA account/)).toBeVisible();
    expect(screen.getByRole('link', {name: 'Open Users'})).toHaveAttribute('href', '/users');
    expect(api.sent('POST', '/api/chat/me/codes')).toHaveLength(0);
});

it('lets the operator get a new code when the link code expires', async () => {
    const api = base({'POST /api/chat/me/codes': () => ({code: 'AVA-4K7Q', expires_at: now() + 5, expected_link_id: 'link-1'})});
    bot = installed('telegram');
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'telegram', bizName: 'Tahoe Tram'}));
    page();
    expect(await screen.findByText('AVA-4K7Q')).toBeVisible();
    await tick(6000);
    expect(await screen.findByText('This link code expired.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Get a new code'}));
    await waitFor(() => expect(api.sent('POST', '/api/chat/me/codes')).toHaveLength(2));
});

it('keeps the Done choices when saving fails and lets the operator try again', async () => {
    let attempts = 0;
    const api = base({'PUT /api/chat/me/feed': () => (++attempts === 1 ? fail(503) : {level: 'digest_only'})});
    bot = installed('slack');
    links = [{id: 'link-9', channel: 'slack'}];
    const onFinish = vi.fn();
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 5, channel: 'slack', botName: 'Max'}));
    page({onFinish});
    fireEvent.click(await screen.findByRole('switch', {name: 'Call cards'}));
    fireEvent.click(screen.getByRole('button', {name: 'Go to AVA Bot'}));
    expect(await screen.findByText('AVA could not save these choices.')).toBeVisible();
    expect(onFinish).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: 'Try again'}));
    await waitFor(() => expect(onFinish).toHaveBeenCalled());
    expect(api.sent('PUT', '/api/chat/me/feed').slice(-1)[0]).toEqual({channel: 'slack', level: 'digest_only'});
});

it('polls the bot every 3 s during the flow', async () => {
    // An installed service: no install request (and its extra status read) races the interval count.
    const api = base({'GET /api/ava-bot/summary': summary('offline')});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'telegram'}));
    page();
    await screen.findByLabelText('Bot token');
    await waitFor(() => expect(api.sent('GET', '/api/chat/bot').length).toBeGreaterThan(0));
    const before = api.sent('GET', '/api/chat/bot').length;
    await tick(3100);
    expect(api.sent('GET', '/api/chat/bot').length).toBe(before + 1);
});

it('points to the Channels form when this server has no guided WhatsApp service yet', async () => {
    const api = base({'GET /api/chat/bot/channels/whatsapp/service': fail(404)});
    const onOpenChannels = vi.fn();
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 2, channel: 'whatsapp'}));
    page({onOpenChannels});
    expect(await screen.findByRole('button', {name: /WhatsApp/})).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', {name: 'Continue'}));
    expect(await screen.findByText('Guided WhatsApp setup arrives in the next update.')).toBeVisible();
    expect(screen.queryByLabelText('Phone number')).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: 'Set up under Channels → WhatsApp'}));
    expect(onOpenChannels).toHaveBeenCalled();
    expect(api.sent('POST', '/api/chat/bot/channels/whatsapp/service')).toHaveLength(0);
    expect(api.calls.some(call => call.url === '/api/chat/bot/channels/whatsapp/groups')).toBe(false);
    expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
});

it('adds the install failure detail under the one-line message on step 3 and keeps Try again', async () => {
    const api = base({'GET /api/ava-bot/summary': {...summary('not_installed', 'failed'),
        connection: {channel: null, status: 'not_installed', install_error: 'failed', install_error_detail: 'Image download failed: network unreachable'}}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'telegram'}));
    page();
    const alert = (await screen.findByText('Image download failed: network unreachable')).closest('[role="alert"]')!;
    expect(alert).toHaveTextContent('The chat service could not be installed.');
    fireEvent.click(screen.getByRole('button', {name: 'Try again'}));
    await waitFor(() => expect(api.sent('POST', '/api/chat/bot/retry')).toHaveLength(1));
});

it('shows the detail from a failed install request', async () => {
    base({'POST /api/chat/bot/retry': fail(503, 'Docker is not running on this server.')});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 2}));
    page();
    const alert = (await screen.findByText('Docker is not running on this server.')).closest('[role="alert"]')!;
    expect(alert).toHaveTextContent('The chat service could not be installed.');
    expect(screen.getByRole('button', {name: 'Try again'})).toBeVisible();
});

it('does not skip ahead when the channel was already ready on arrival', async () => {
    base();
    bot = freshStatus({enabled: true, channel_state: 'ready', installation_epoch: 1, telegram_username: 'frontdesk_bot'});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 3, channel: 'telegram'}));
    page();
    expect(await screen.findByText('@frontdesk_bot is connected and ready.')).toBeVisible();
    await tick(3100);
    expect(screen.getByRole('heading', {name: 'Create your Telegram bot'})).toBeVisible();
});

it.each([
    ['telegram', 'Open in Telegram', 'Continue unlocks after you press Start in Telegram.'],
    ['whatsapp', 'Open chat', 'Continue unlocks after you send the code to the number.'],
] as const)('offers the %s link, a QR code and the code at once, and keeps Continue locked until linked', async (channel, button, hint) => {
    base();
    bot = installed(channel);
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel, bizName: 'Tahoe Tram'}));
    page();
    expect(await screen.findByText(hint)).toBeVisible();
    expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
    const deep = channel === 'telegram' ? 'https://t.me/frontdesk_bot?start=avl_fixture' : 'https://wa.me/15550100?text=AVA-4K7Q';
    expect(await screen.findByRole('link', {name: button})).toHaveAttribute('href', deep);
    const qr = screen.getByRole('img', {name: /QR code to link/});
    expect(qr.tagName.toLowerCase()).toBe('svg');
    expect(qr).toHaveAttribute('data-value', deep);
    expect(qr.querySelector('path')?.getAttribute('d')?.length).toBeGreaterThan(100);
    expect(screen.getByText('Or scan with your phone')).toBeVisible();
    expect(screen.getByText(channel === 'telegram' ? 'In Telegram, find @frontdesk_bot, press Start and send this code:' : 'Send this code to +15550100 from your WhatsApp:')).toBeVisible();
    expect(screen.getByText('AVA-4K7Q')).toBeVisible();
    expect(screen.getByText(/Expires at/).querySelector('time')).toHaveAttribute('datetime');
    expect(screen.queryByText(/Link didn’t open/)).toBeNull();
    const write = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(window, 'isSecureContext', {value: true, configurable: true});
    Object.defineProperty(navigator, 'clipboard', {value: {writeText: write}, configurable: true});
    fireEvent.click(screen.getByRole('button', {name: 'Copy'}));
    expect(await screen.findByText('Code copied.')).toBeVisible();
    expect(write).toHaveBeenCalledWith('AVA-4K7Q');
    expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
    links = [{id: 'link-1', channel}];
    await tick(2100);
    await waitFor(() => expect(screen.getByRole('button', {name: 'Continue'})).toBeEnabled());
});

it('falls back to step 2 when a stored Done no longer has an installed channel, keeping the stored choices', async () => {
    base();
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 5, channel: 'slack', wamode: 'own', botName: 'Max', bizName: 'Tahoe', language: 'de'}));
    page();
    expect(await screen.findByRole('heading', {name: 'Where should AVA reach you?'})).toBeVisible();
    expect(screen.queryByRole('heading', {name: 'Max is live'})).toBeNull();
    expect(screen.getByRole('button', {name: /Slack/})).toHaveAttribute('aria-pressed', 'true');
    // Storage is written in an effect after the render that shows step 2.
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY)!)).toEqual({step: 2, channel: 'slack', wamode: 'own', botName: 'Max', bizName: 'Tahoe', language: 'de'}));
});

it('falls back to linking when a stored Done has no link for this account on that channel', async () => {
    base({'GET /api/ava-bot/summary': summary('online')});
    bot = installed('telegram');
    links = [{id: 'other', channel: 'slack'}];
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 5, channel: 'telegram', botName: 'Max', bizName: 'Tahoe Tram'}));
    page();
    expect(await screen.findByRole('link', {name: 'Open in Telegram'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
    expect(screen.queryByText('Linked · AVA sent you a first message.')).toBeNull();
});

it('stays on Done when the channel is installed and this account is linked', async () => {
    base({'GET /api/ava-bot/summary': summary('online')});
    bot = installed('telegram');
    links = [{id: 'link-1', channel: 'telegram'}];
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 5, channel: 'telegram', botName: 'Max'}));
    page({onClose: vi.fn()});
    expect(await screen.findByRole('heading', {name: 'Max is live'})).toBeVisible();
    await tick(3100);
    expect(screen.getByRole('heading', {name: 'Max is live'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Close setup'})).toBeVisible();
});

it('treats a 409 from the install request as already running, not as a failure', async () => {
    const api = base({'POST /api/chat/bot/retry': fail(409, 'Bot is running or an installation retry is in progress.')});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 2}));
    page();
    await waitFor(() => expect(api.sent('POST', '/api/chat/bot/retry')).toHaveLength(1));
    await tick(100);
    expect(screen.queryByText(/could not be installed/)).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByRole('button', {name: 'Continue'})).toBeEnabled();
});

it.each([
    [{status: 'installed', bot_reporting: true}],
    [{status: 'not_installed', bot_reporting: true}],
])('does not ask for an install when the bot already reports (%o)', async connection => {
    const api = base({'GET /api/ava-bot/summary': {...summary(), connection: {channel: null, install_error: null, last_report_at: null, ...connection}}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 2}));
    page();
    await waitFor(() => expect(api.sent('GET', '/api/ava-bot/summary').length).toBeGreaterThan(0));
    await tick(200);
    expect(api.sent('POST', '/api/chat/bot/retry')).toHaveLength(0);
    expect(screen.getByRole('button', {name: 'Continue'})).toBeEnabled();
});

it('shows the Slack code path without a QR code', async () => {
    base();
    bot = freshStatus({channels: {whatsapp: nativeStatus, slack: {...nativeStatus, enabled: true, channel_state: 'ready', installation_epoch: 2, derived: {team_id: 'T01', app_id: 'A01'}}}});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'slack', bizName: 'Tahoe Tram'}));
    page();
    expect(await screen.findByText('In Slack, open AVA’s Messages tab and send this code:')).toBeVisible();
    expect(screen.getByText('AVA-4K7Q')).toBeVisible();
    expect(screen.queryByRole('img', {name: /QR code/})).toBeNull();
});

it('offers Auto as the reply language and saves a chosen language once the link appears', async () => {
    const api = base({'PUT /api/chat/me/language': {effective_language: 'pt'}});
    bot = installed('telegram');
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'telegram'}));
    page();
    const select = await screen.findByLabelText('Reply language');
    expect(select).toHaveValue('');
    expect(screen.getByRole('option', {name: 'Auto · follows your chat app'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'Help for Reply language'})).toBeVisible();
    fireEvent.change(select, {target: {value: 'pt'}});
    await waitFor(() => expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY)!).language).toBe('pt'));
    expect(api.sent('PUT', '/api/chat/me/language')).toHaveLength(0);
    links = [{id: 'link-1', channel: 'telegram'}];
    await tick(2100);
    await waitFor(() => expect(api.sent('PUT', '/api/chat/me/language')).toEqual([{channel: 'telegram', language: 'pt'}]));
});

it('saves nothing for Auto after linking', async () => {
    const api = base();
    bot = installed('telegram');
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'telegram'}));
    page();
    await screen.findByLabelText('Reply language');
    links = [{id: 'link-1', channel: 'telegram'}];
    await tick(2100);
    await screen.findByText('Linked · AVA sent you a first message.');
    expect(api.sent('PUT', '/api/chat/me/language')).toHaveLength(0);
});

it.each([
    [{language: 'pt'}, null, 'Language: Português'],
    [{}, 'es', 'Language: Auto · business default Español'],
    [{}, '', 'Language: Auto · business default English'],
])('states the reply language on Done %#', async (stored, businessDefault, line) => {
    base({'GET /api/chat/business-profile': {...profile, profile: {...profile.profile, language: businessDefault ?? ''}}, 'GET /api/ava-bot/summary': summary('online')});
    bot = installed('telegram');
    links = [{id: 'link-1', channel: 'telegram'}];
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 5, channel: 'telegram', botName: 'Max', ...stored}));
    page();
    expect(await screen.findByText(line)).toBeVisible();
});

it('confirms names already saved in Profile as a linked line, with Edit here revealing the fields', async () => {
    base({'GET /api/chat/business-profile': {...profile, profile: {...profile.profile, bot_name: 'Max', business_name: 'Tahoe Tram'}}});
    bot = installed('telegram');
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'telegram'}));
    const onOpenProfile = vi.fn();
    page({onOpenProfile});
    expect(await screen.findByRole('link', {name: 'Tahoe Tram'})).toHaveAttribute('href', '/ava-bot#profile');
    expect(screen.getByRole('link', {name: 'Max'})).toBeVisible();
    expect(screen.queryByLabelText('Your business')).toBeNull();
    expect(screen.queryByLabelText('Assistant’s name')).toBeNull();
    expect(await screen.findByRole('link', {name: 'Open in Telegram'})).toBeVisible();
    fireEvent.click(screen.getByRole('link', {name: 'Profile'}));
    expect(onOpenProfile).toHaveBeenCalledTimes(1);
    expect(JSON.parse(sessionStorage.getItem(STORAGE_KEY)!)).toMatchObject({step: 4, botName: 'Max', bizName: 'Tahoe Tram'});
    fireEvent.click(screen.getByRole('button', {name: 'Edit here'}));
    expect(screen.getByLabelText('Your business')).toHaveValue('Tahoe Tram');
    expect(screen.getByLabelText('Assistant’s name')).toHaveValue('Max');
});

it('keeps the link disabled until a business name is entered', async () => {
    base();
    bot = installed('telegram');
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 4, channel: 'telegram'}));
    page();
    expect(await screen.findByText('Enter your business name first.')).toBeVisible();
    expect(screen.getByRole('button', {name: 'Open in Telegram'})).toBeDisabled();
    expect(screen.queryByRole('link', {name: 'Open in Telegram'})).toBeNull();
    expect(screen.queryByRole('img', {name: /QR code/})).toBeNull();
    expect(screen.queryByText('AVA-4K7Q')).toBeNull();
    expect(screen.getByLabelText('Assistant’s name')).toHaveValue('AVA');
    fireEvent.change(screen.getByLabelText('Your business'), {target: {value: 'Tahoe Tram'}});
    expect(await screen.findByRole('link', {name: 'Open in Telegram'})).toBeVisible();
    expect(screen.getByText('AVA-4K7Q')).toBeVisible();
    expect(screen.queryByText('Enter your business name first.')).toBeNull();
});

it.each([
    ['', 'Add your business name under Profile'],
    ['Tahoe Tram', 'Profile'],
])('links Done to Profile for the names (business "%s")', async (bizName, link) => {
    base({'GET /api/ava-bot/summary': summary('online')});
    bot = installed('telegram');
    links = [{id: 'link-1', channel: 'telegram'}];
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 5, channel: 'telegram', botName: 'Max', bizName}));
    const onOpenProfile = vi.fn();
    page({onOpenProfile});
    const profileLink = await screen.findByRole('link', {name: link});
    if (bizName) expect(profileLink.closest('p')).toHaveTextContent('Assistant Max · business Tahoe Tram · change under Profile.');
    else expect(screen.queryByText(/change under/)).toBeNull();
    fireEvent.click(profileLink);
    expect(onOpenProfile).toHaveBeenCalledTimes(1);
});


it('shows the exact paused conflict from an installation retry', async () => {
    const pause='Chat is paused. Complete the clock or signing-metadata recovery shown under AVA Bot Connection before retrying.';
    base({'POST /api/chat/bot/retry': fail(409, pause)});
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify({step: 2}));
    page();
    expect(await screen.findByText(pause)).toBeVisible();
});
