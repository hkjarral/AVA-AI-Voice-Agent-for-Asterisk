// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import StepModel from './StepModel';
import { fail, routes, type Table } from './testRoutes';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const models = (extra: object = {}) => ({provider: 'openai_llm', source: 'vendor', error: null, ...extra,
    models: [{id: 'gpt-6-luna', note: 'Good default.', tools: true}, {id: 'text-only', tools: false}, {id: 'mystery-model', tools: null}]});
function setup(extra: Table = {}) {
    const api = routes({
        'GET /api/assistant/status': {enabled: false, provider: null, providers: ['openai_llm', 'groq_llm']},
        'GET /api/assistant/models': models(),
        'POST /api/assistant/models/check': {ok: true, listed: true, tool_call: true, latency_ms: 1200, error: null},
        'PUT /api/assistant/selection': {enabled: true, provider: 'openai_llm', model: 'gpt-6-luna', apply: {hot_reload: true, restart_required: false}},
        ...extra,
    });
    const onDone = vi.fn();
    render(<MemoryRouter><StepModel onDone={onDone}/></MemoryRouter>);
    return {api, onDone};
}
const choose = async (card = /Your OpenAI key/) => fireEvent.click(await screen.findByRole('button', {name: card}));

it('lists the key’s models with notes inside rows, greys tool-less ones and shows unknown ids', async () => {
    setup();
    await choose();
    expect(await screen.findByRole('radio', {name: /gpt-6-luna.*Good default/})).toBeEnabled();
    expect(screen.getByRole('radio', {name: /text-only.*Cannot use tools/})).toBeDisabled();
    expect(screen.getByRole('radio', {name: /mystery-model/})).toBeEnabled();
    expect(screen.getByRole('button', {name: 'Continue'})).toBeDisabled();
});

it('falls back to the known list when the vendor cannot be reached', async () => {
    setup({'GET /api/assistant/models': models({source: 'static', error: {code: 'unreachable', message: 'timeout'}})});
    await choose();
    expect(await screen.findByText('Could not reach OpenAI; showing known models.')).toBeVisible();
});

it('notes the Groq tool-call switch and engine restart in one line', async () => {
    setup();
    await choose(/Your Groq key/);
    expect(await screen.findByText(/Turns on tool calls for this key, also on calls; AVA restarts its engine/)).toBeVisible();
});

it.each([
    [{ok: false, listed: false, error: {code: 'not_listed', message: 'x'}}, 'Not offered to this key.'],
    [{ok: false, listed: true, error: {code: 'rejected', message: 'The vendor refused this model for your account.'}}, 'The vendor refused this model for your account.'],
])('shows a failed model check in one line with Try another model %#', async (result, line) => {
    setup({'POST /api/assistant/models/check': result});
    await choose();
    fireEvent.click(await screen.findByRole('radio', {name: /gpt-6-luna/}));
    expect(await screen.findByText(line)).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Try another model'}));
    expect(screen.getByRole('radio', {name: /gpt-6-luna/})).toHaveAttribute('aria-checked', 'false');
    expect(screen.queryByText(line)).toBeNull();
});

it('checks a typed model name when the field loses focus', async () => {
    const {api} = setup();
    await choose();
    fireEvent.click(await screen.findByRole('radio', {name: /Another model/}));
    const field = screen.getByLabelText('Exact model name');
    fireEvent.change(field, {target: {value: 'bad name!'}});
    expect(screen.getByText(/Use letters, digits/)).toBeVisible();
    fireEvent.change(field, {target: {value: 'gpt-6-luna-preview'}});
    fireEvent.blur(field);
    expect(await screen.findByText(/gpt-6-luna-preview is ready · answered in 1.2 s/)).toBeVisible();
    expect(api.sent('POST', '/api/assistant/models/check')).toEqual([{provider: 'openai_llm', model: 'gpt-6-luna-preview'}]);
});

it('says when the saved model is not eligible and lets the operator pick another', async () => {
    const {onDone} = setup({'PUT /api/assistant/selection': fail(409, 'not_eligible')});
    await choose();
    fireEvent.click(await screen.findByRole('radio', {name: /gpt-6-luna/}));
    fireEvent.click(await screen.findByRole('button', {name: 'Continue'}));
    expect(await screen.findByText('This model is not offered to this key.')).toBeVisible();
    expect(screen.getAllByRole('button', {name: 'Try another model'})).toHaveLength(1);
    expect(onDone).not.toHaveBeenCalled();
});

it('waits for active calls before the engine restart and allows continuing', async () => {
    const {onDone} = setup({'PUT /api/assistant/selection': {enabled: true, provider: 'groq_llm', model: 'gpt-6-luna',
        apply: {hot_reload: false, restart_required: true}, restart: {required: true, started: false, waiting_for_calls: 2}}});
    await choose();
    fireEvent.click(await screen.findByRole('radio', {name: /gpt-6-luna/}));
    fireEvent.click(await screen.findByRole('button', {name: 'Continue'}));
    expect(await screen.findByText('Waiting for 2 calls to finish')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Continue anyway'}));
    expect(onDone).toHaveBeenCalledWith(false);
});

it('adds a key inline, selects its card and lists its models', async () => {
    const {api} = setup({'POST /api/assistant/keys': {provider: 'deepseek_llm', chat_base_url: 'https://api.deepseek.com', chat_model: 'deepseek-chat',
        restart: {required: true, started: true, waiting_for_calls: 0}}});
    await choose(/\+ Add a key/);
    fireEvent.change(screen.getByLabelText('Vendor'), {target: {value: 'deepseek'}});
    expect(screen.getByRole('option', {name: 'Gemini'})).toBeEnabled();
    fireEvent.change(screen.getByLabelText('API key'), {target: {value: 'sk-placeholder-test-key'}});
    fireEvent.click(screen.getByRole('button', {name: 'Check key'}));
    expect(await screen.findByRole('button', {name: /Your DeepSeek key/})).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('AVA is restarting its engine · no calls in progress.')).toBeVisible();
    expect(api.sent('POST', '/api/assistant/keys')).toEqual([{vendor: 'deepseek', api_key: 'sk-placeholder-test-key', base_url: null, label: null}]);
    await waitFor(() => expect(api.calls.some(call => call.url === '/api/assistant/models')).toBe(true));
    expect(screen.queryByDisplayValue('sk-placeholder-test-key')).toBeNull();
});

it('reports a rejected key without saving it and offers another try', async () => {
    setup({'POST /api/assistant/keys': fail(409, 'key_rejected')});
    await choose(/\+ Add a key/);
    fireEvent.change(screen.getByLabelText('API key'), {target: {value: 'sk-bad'}});
    fireEvent.click(screen.getByRole('button', {name: 'Check key'}));
    expect(await screen.findByText('Key rejected by OpenAI.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Try again'}));
    expect(screen.getByLabelText('API key')).toHaveValue('');
});

it('requires a base URL for any other OpenAI-compatible endpoint', async () => {
    setup();
    await choose(/\+ Add a key/);
    fireEvent.change(screen.getByLabelText('Vendor'), {target: {value: 'other'}});
    fireEvent.change(screen.getByLabelText('API key'), {target: {value: 'sk-x'}});
    expect(screen.getByRole('button', {name: 'Check key'})).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Base URL'), {target: {value: 'https://llm.example.com/v1'}});
    expect(screen.getByRole('button', {name: 'Check key'})).toBeEnabled();
});

it('can be skipped with the consequence stated', async () => {
    const {onDone} = setup();
    fireEvent.click(await screen.findByRole('button', {name: 'Skip for now'}));
    expect(screen.getByText(/built-in call findings only until you pick a model/)).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Continue'}));
    expect(onDone).toHaveBeenCalledWith(true);
});

it('offers a retry when the saved keys cannot be read', async () => {
    let attempts = 0;
    setup({'GET /api/assistant/status': () => (++attempts === 1 ? fail(503) : {enabled: false, provider: null, providers: ['openai_llm']})});
    fireEvent.click(await screen.findByRole('button', {name: 'Try again'}));
    expect(await screen.findByRole('button', {name: /Your OpenAI key/})).toBeVisible();
});

it('starts from the default agent’s text provider when no assistant provider is saved', async () => {
    setup({'GET /api/agents': [{is_default: 0, provider: 'other'}, {is_default: 1, provider: 'pipeline', extra_json: '{"pipeline":"front_desk"}'}],
        'GET /api/config/yaml': {content: 'pipelines:\n  front_desk:\n    llm: groq_llm\n'}});
    await waitFor(() => expect(screen.getByRole('button', {name: /Your Groq key/})).toHaveAttribute('aria-pressed', 'true'));
    expect(screen.getByRole('button', {name: /Your OpenAI key/})).toHaveAttribute('aria-pressed', 'false');
});

it('keeps the saved assistant provider ahead of the default agent', async () => {
    const {api} = setup({'GET /api/assistant/status': {enabled: true, provider: 'openai_llm', providers: ['openai_llm', 'groq_llm']}});
    await waitFor(() => expect(screen.getByRole('button', {name: /Your OpenAI key/})).toHaveAttribute('aria-pressed', 'true'));
    expect(api.calls.some(call => call.url === '/api/agents')).toBe(false);
});

it('greys keys the assistant cannot use with a one-line reason', async () => {
    setup({'GET /api/assistant/status': {enabled: false, provider: null, providers: ['openai_llm'], ineligible: [
        {provider: 'google_llm', reason: 'google'}, {provider: 'openai_realtime', reason: 'realtime'}, {provider: 'deepseek_llm', reason: 'no_tools'}]}});
    expect(await screen.findByRole('button', {name: /Not available for the assistant yet/})).toBeDisabled();
    expect(screen.getByRole('button', {name: /Voice only/})).toBeDisabled();
    expect(screen.getByRole('button', {name: /Needs tool calls/})).toBeDisabled();
});

it('shows no greyed cards when the server does not list ineligible keys', async () => {
    setup();
    await screen.findByRole('button', {name: /Your OpenAI key/});
    expect(screen.queryAllByRole('button').filter(button => (button as HTMLButtonElement).disabled && /Saved under/.test(button.textContent ?? ''))).toHaveLength(0);
});

it('lets the operator pick a Groq key without tool calls and says saving turns them on', async () => {
    const {api} = setup({'GET /api/assistant/status': {enabled: false, provider: null, providers: ['openai_llm'],
        ineligible: [{provider: 'groq_llm', reason: 'no_tools'}, {provider: 'google_llm', reason: 'google'}]}});
    const groq = await screen.findByRole('button', {name: /Your Groq key/});
    expect(groq).toBeEnabled();
    expect(screen.getByRole('button', {name: /Not available for the assistant yet/})).toBeDisabled();
    fireEvent.click(groq);
    expect(await screen.findByText(/Turns on tool calls for this key, also on calls; AVA restarts its engine/)).toBeVisible();
    fireEvent.click(await screen.findByRole('radio', {name: /gpt-6-luna/}));
    fireEvent.click(await screen.findByRole('button', {name: 'Continue'}));
    await waitFor(() => expect(api.sent('PUT', '/api/assistant/selection')).toEqual([{enabled: true, provider: 'groq_llm', model: 'gpt-6-luna'}]));
});

it('hides retired, dated and non-chat models behind one link and counts only the visible rows', async () => {
    setup({'GET /api/assistant/models': {provider: 'openai_llm', source: 'vendor', error: null, hidden_count: 4, models: [
        {id: 'gpt-4.1', note: 'Reliable with tools.', tools: true},
        {id: 'gpt-4.1-2025-04-14', note: 'Dated version of gpt-4.1', tools: true, snapshot: true},
        {id: 'gpt-3.5-turbo', tools: true, retired: true},
        {id: 'gpt-4o-transcribe', tools: null},
        {id: 'text-embedding-3-small', tools: null},
    ]}});
    await choose();
    expect(await screen.findByText(/Your OpenAI key: 1 model\b/)).toBeVisible();
    expect(screen.getAllByRole('radio').map(row => row.textContent)).toEqual([expect.stringContaining('gpt-4.1'), expect.stringContaining('Another model')]);
    fireEvent.click(screen.getByRole('button', {name: 'Show 4 more (older and dated versions)'}));
    expect(screen.getByRole('radio', {name: /gpt-4.1-2025-04-14.*Dated version of gpt-4.1/})).toBeEnabled();
    expect(screen.getByRole('radio', {name: /gpt-3.5-turbo.*Retired by the vendor/})).toBeDisabled();
    expect(screen.getByRole('radio', {name: /gpt-4o-transcribe.*Not a chat model/})).toBeDisabled();
    expect(screen.getByRole('radio', {name: /text-embedding-3-small.*Not a chat model/})).toBeDisabled();
    expect(screen.queryByRole('button', {name: /Show .* more/})).toBeNull();
    expect(screen.getByText(/Your OpenAI key: 1 model\b/)).toBeVisible();
});

it('offers Gemini when adding a key', async () => {
    const {api} = setup({'POST /api/assistant/keys': {provider: 'gemini_llm', restart: {required: false}}});
    expect(await screen.findByRole('button', {name: /\+ Add a key.*Gemini/})).toBeVisible();
    await choose(/\+ Add a key/);
    fireEvent.change(screen.getByLabelText('Vendor'), {target: {value: 'gemini'}});
    fireEvent.change(screen.getByLabelText('API key'), {target: {value: 'placeholder-gemini-key'}});
    fireEvent.click(screen.getByRole('button', {name: 'Check key'}));
    expect(await screen.findByRole('button', {name: /Your Gemini key/})).toHaveAttribute('aria-pressed', 'true');
    expect(api.sent('POST', '/api/assistant/keys')).toEqual([{vendor: 'gemini', api_key: 'placeholder-gemini-key', base_url: null, label: null}]);
});

it('reuses a saved Google key for the assistant without the key passing through the browser', async () => {
    const {api} = setup({
        'GET /api/assistant/status': {enabled: false, provider: null, providers: ['openai_llm'],
            ineligible: [{provider: 'google_llm', reason: 'google', reuse_as: 'gemini', reuse_from: 'google_llm'}, {provider: 'openai_realtime', reason: 'realtime'}]},
        'POST /api/assistant/keys': {provider: 'gemini_llm', chat_model: 'gemini-flash', restart: {required: true, started: true, waiting_for_calls: 0}},
    });
    expect(await screen.findByRole('button', {name: /Your Google key.*Not available for the assistant yet/})).toBeDisabled();
    expect(screen.getAllByRole('button', {name: /for the assistant$/})).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', {name: 'Use google_llm for the assistant'}));
    expect(await screen.findByRole('button', {name: /Your Gemini key.*gemini_llm/})).toHaveAttribute('aria-pressed', 'true');
    expect(api.sent('POST', '/api/assistant/keys')).toEqual([{vendor: 'gemini', reuse_from: 'google_llm'}]);
    await waitFor(() => expect(api.calls.some(call => call.url === '/api/assistant/models')).toBe(true));
    expect(screen.getByText('AVA is restarting its engine · no calls in progress.')).toBeVisible();
});

it('offers another try when the saved Google key cannot be reused', async () => {
    let attempts = 0;
    const {api} = setup({
        'GET /api/assistant/status': {enabled: false, provider: null, providers: [], ineligible: [{provider: 'google_llm', reason: 'google', reuse_as: 'gemini', reuse_from: 'google_llm'}]},
        'POST /api/assistant/keys': () => (++attempts === 1 ? fail(409, 'key_rejected') : {provider: 'gemini_llm'}),
    });
    fireEvent.click(await screen.findByRole('button', {name: 'Use google_llm for the assistant'}));
    expect(await screen.findByText('Key rejected by Gemini.')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Try again'}));
    expect(await screen.findByRole('button', {name: /Your Gemini key.*gemini_llm/})).toHaveAttribute('aria-pressed', 'true');
    expect(api.sent('POST', '/api/assistant/keys')).toHaveLength(2);
});
