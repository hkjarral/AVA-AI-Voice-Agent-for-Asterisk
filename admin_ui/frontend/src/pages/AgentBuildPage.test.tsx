// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AgentBuildPage from './AgentBuildPage';

vi.mock('axios');
const access = vi.hoisted(() => ({
    capabilities: ['config.approve'],
    isAdmin: true,
    user: { username: 'operator-one' },
}));
vi.mock('../auth/AuthContext', () => ({ useAuth: () => access }));
const ref = { id: 'p_fixture', version: 1, content_hash: 'a'.repeat(64), summary: 'Draft reception' };
const change = (path: string, after: unknown) => ({ path, before: { missing: true }, after });
const proposal = {
    ...ref,
    kind: 'agent_create',
    target: 'agent:front_desk',
    state: 'pending',
    changes: [
        change('display_name', 'Front desk'),
        change('extra_json.pipeline', 'studio'),
        change('greeting', 'Good morning'),
        change('is_active', true),
        change('is_default', true),
    ],
    reasons: {
        display_name: 'Names the reception team.',
        'extra_json.pipeline': 'Configured local pipeline.',
        greeting: 'Welcomes visitors.',
        is_active: 'Ordinary creation activates the agent.',
        is_default: 'There are no active agents yet.',
    },
};
let enabled = true;
let allowed = true;
beforeEach(() => {
    vi.resetAllMocks();
    access.capabilities = ['config.approve'];
    enabled = true;
    allowed = true;
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url.endsWith('/status')
            ? { enabled }
            : url.endsWith('/gate')
              ? { open: allowed }
              : url.endsWith('/templates')
                ? [
                      {
                          id: 'support',
                          display_name: 'Support',
                          greeting: 'Hello support',
                          prompt: 'Help callers.',
                      },
                  ]
                : url.endsWith('/yaml')
                  ? { content: 'pipelines: {studio: {llm: local}}' }
                  : url.endsWith('/dialplan')
                    ? { dialplan: 'same real dialplan response' }
                    : url.endsWith(ref.id)
                      ? proposal
                      : { tools: [] },
    }));
    vi.mocked(axios.post).mockImplementation(async url => ({
        data: url.endsWith('/ask')
            ? { proposals: [ref] }
            : url.endsWith('/approve')
              ? { agent_slug: 'front_desk', applied_revs: [43] }
              : url === '/api/agents'
                ? { slug: 'support', save_receipt: { revisions: [44] } }
                : {
                      greeting: 'Preview greeting',
                      reply: '',
                      engine: { provider: 'local', model: 'fixture', mode: 'native_text' },
                      notes: [],
                      trace: [],
                      total_ms: 1,
                      would_call: [],
                  },
    }));
});
function view() {
    render(
        <MemoryRouter>
            <AgentBuildPage />
        </MemoryRouter>
    );
}
async function describe() {
    fireEvent.change(await screen.findByLabelText('Describe your agent'), {
        target: { value: 'A front desk.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Draft agent' }));
    await screen.findByDisplayValue('Front desk');
}
it('loads the bound proposal, explains each choice, saves an edit and approves only the revised version', async () => {
    view();
    await describe();
    expect(screen.getByText(proposal.reasons.greeting)).toBeVisible();
    expect(screen.getByText('This agent will be active.')).toBeVisible();
    expect(screen.getByText('This agent will become the default.')).toBeVisible();
    const field = screen.getByLabelText('Greeting');
    const newer = {
        ...proposal,
        version: 2,
        content_hash: 'b'.repeat(64),
        changes: proposal.changes.map(x => (x.path === 'greeting' ? { ...x, after: 'Welcome!' } : x)),
    };
    vi.mocked(axios.patch).mockResolvedValue({ data: newer });
    fireEvent.change(field, { target: { value: 'Welcome!' } });
    fireEvent.blur(field);
    await waitFor(() =>
        expect(axios.patch).toHaveBeenCalledWith(
            '/api/assistant/proposals/p_fixture',
            expect.objectContaining({
                version: 1,
                content_hash: ref.content_hash,
                changes: expect.arrayContaining([change('greeting', 'Welcome!')]),
            })
        )
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Talk to it' }));
    expect(await within(screen.getByRole('dialog')).findByText('Preview greeting')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith(
        '/api/agents/test/turn',
        expect.objectContaining({ agent: { draft: expect.objectContaining({ greeting: 'Welcome!' }) } }),
        expect.anything()
    );
    fireEvent.keyDown(document, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: 'Create agent' }));
    expect(await screen.findByRole('link', { name: 'Open agent editor' })).toHaveAttribute(
        'href',
        '/agents/front_desk/edit'
    );
    expect(screen.getByRole('link', { name: /revision 43/i })).toHaveAttribute('href', '/changes?rev=43');
    expect(await screen.findByText('same real dialplan response')).toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledWith('/api/assistant/proposals/p_fixture/approve', {
        version: 2,
        content_hash: newer.content_hash,
    });
});
it('keeps a superseded draft visible, explicitly redrafts, and never claims a creation', async () => {
    view();
    await describe();
    vi.mocked(axios.post).mockRejectedValueOnce({
        response: { status: 409, data: { detail: 'superseded' } },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create agent' }));
    expect(await screen.findByText(/Your configuration changed since this draft was made/)).toBeVisible();
    expect(screen.getByDisplayValue('Front desk')).toBeVisible();
    expect(screen.queryByRole('link', { name: 'Open agent editor' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Redraft' }));
    await waitFor(() =>
        expect(vi.mocked(axios.post).mock.calls.filter(([p]) => p.endsWith('/ask'))).toHaveLength(2)
    );
});
it.each([
    [true, false],
    [false, true],
])('uses ordinary Agents and templates with enabled=%s, gate=%s', async (on, open) => {
    enabled = on;
    allowed = open;
    view();
    expect(await screen.findByText(/enable descriptions/i)).toBeVisible();
    expect(screen.getByLabelText('Display name')).toHaveValue('');
    fireEvent.change(screen.getByLabelText('Template'), { target: { value: 'support' } });
    expect(screen.getByLabelText('Greeting')).toHaveValue('Hello support');
    fireEvent.change(screen.getByLabelText('Engine'), { target: { value: 'studio' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create agent' }));
    expect(await screen.findByRole('link', { name: 'Open agent editor' })).toHaveAttribute(
        'href',
        '/agents/support/edit'
    );
    expect(axios.post).toHaveBeenCalledWith(
        '/api/agents',
        expect.objectContaining({
            display_name: 'Support',
            prompt: 'Help callers.',
            extra_json: expect.stringContaining('studio'),
        })
    );
    expect(vi.mocked(axios.post).mock.calls.map(c => c[0])).not.toContain('/api/assistant/ask');
});
it('shows an access explanation without issuing any requests for a non-approver', () => {
    access.capabilities = [];
    view();
    expect(screen.getByText("You don't have access to this page")).toBeVisible();
    expect(axios.get).not.toHaveBeenCalled();
    expect(axios.post).not.toHaveBeenCalled();
});

it('clears a reviewed draft when the signed-in administrator changes', async () => {
    const session = render(
        <MemoryRouter>
            <AgentBuildPage />
        </MemoryRouter>
    );
    await describe();
    access.user.username = 'operator-two';
    try {
        session.rerender(
            <MemoryRouter>
                <AgentBuildPage />
            </MemoryRouter>
        );
        expect(screen.queryByDisplayValue('Front desk')).toBeNull();
        expect(screen.getByLabelText('Display name')).toHaveValue('');
    } finally {
        access.user.username = 'operator-one';
    }
});
it('uses the existing shell main landmark', () => {
    render(
        <MemoryRouter>
            <main>
                <AgentBuildPage />
            </main>
        </MemoryRouter>
    );
    expect(screen.getAllByRole('main')).toHaveLength(1);
});

it('preserves manual creation when tool discovery is unavailable', async () => {
    enabled = false;
    const get = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((...args) => {
        if (args[0] === '/api/tools/catalog') return Promise.reject(new Error('offline'));
        return get(...args);
    });
    view();
    expect(await screen.findByRole('option', { name: 'studio · pipeline' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Support' })).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/tools/i);
    fireEvent.change(screen.getByLabelText('Display name'), { target: { value: 'Visitor guide' } });
    fireEvent.change(screen.getByLabelText('Engine'), { target: { value: 'studio' } });
    fireEvent.click(screen.getByRole('button', { name: 'Talk to it' }));
    expect(await within(screen.getByRole('dialog')).findByText('Preview greeting')).toBeVisible();
    expect(vi.mocked(axios.post).mock.calls.map(c => c[0])).not.toContain('/api/assistant/ask');
});
it('explains an expired draft and offers redraft without claiming a configuration change', async () => {
    view();
    await describe();
    vi.mocked(axios.post).mockRejectedValueOnce({ response: { status: 409, data: { detail: 'expired' } } });
    fireEvent.click(screen.getByRole('button', { name: 'Create agent' }));
    expect(await screen.findByText('This draft expired before it was approved.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Redraft' })).toBeEnabled();
});

it('explains a draft superseded by an installation change', async () => {
    view();
    await describe();
    const reason = 'created on another installation or before its key changed';
    vi.mocked(axios.post).mockRejectedValueOnce({response:{status:409,data:{detail:{state:'superseded',reason}}}});
    fireEvent.click(screen.getByRole('button', {name:'Create agent'}));
    expect(await screen.findByText('This draft was ' + reason + '.')).toBeVisible();
    expect(screen.getByRole('button', {name:'Redraft'})).toBeVisible();
});
