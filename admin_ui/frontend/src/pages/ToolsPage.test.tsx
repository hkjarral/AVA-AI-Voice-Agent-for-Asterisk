// @vitest-environment jsdom
import {MemoryRouter} from 'react-router-dom';
import type {ReactNode} from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render as renderBase, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import yaml from 'js-yaml';
import ToolsPage from './ToolsPage';
const render=(ui:ReactNode)=>{const wrap=(node:ReactNode)=><MemoryRouter initialEntries={['/tools']}>{node}</MemoryRouter>;const result=renderBase(wrap(ui));return {...result,rerender:(node:ReactNode)=>result.rerender(wrap(node))};};
import {TextArea} from '../components/ui/TextArea';

// These integration tests intentionally mount every real tool form to verify
// draft/OAuth preservation across navigation. Accessibility queries over that
// DOM take longer on shared CI runners than the default five-second budget.
vi.setConfig({ testTimeout: 30000 });

const mocks = vi.hoisted(() => ({
    token: 'test-token', load: vi.fn(), confirm: vi.fn(), refetch: vi.fn(), read: vi.fn(),
    state: { restartRequired: false, applyRequired: false, recommendedApplyMethod: 'none', stateStale: false },
}));
vi.mock('../auth/AuthContext', () => ({ useAuth: () => ({ token: mocks.token }) }));
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: mocks.confirm }) }));
vi.mock('../hooks/useRestartRequired', () => ({ useRestartRequired: () => ({ ...mocks.state, refetch: mocks.refetch, refreshAndRead: mocks.read }) }));
vi.mock('../utils/configCache', () => ({ getCachedConfig: () => null, loadConfigYaml: mocks.load }));
vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), isCancel: () => false } }));
vi.mock('@monaco-editor/react', () => ({
    default: ({ value, onChange }: { value: string; onChange: (value: string) => void }) =>
        <TextArea aria-label="Template source" value={value} onChange={event => onChange(event.target.value)} />,
}));

const fixture = () => ({
    default_provider: 'google_live',
    providers: { google_live: { enabled: true, custom_option: 'preserve-provider' } },
    on_provider_failure: 'hangup', provider_failure_prompt: 'sorry-youre-having-problems',
    tools: {
        ai_identity: { name: 'Test agent', number: '6789' },
        transfer: { enabled: true, technology: 'PJSIP', deferred_audio_drain_timeout_sec: 19, handoff: { enabled: true, message: 'Connecting you.', timeout_sec: 7 }, destinations: { reception: { type: 'extension', target: '100', dialplan_context: 'custom-context', handoff: { mode: 'disabled' } } } },
        attended_transfer: { enabled: false, custom_screening: 'preserve' },
        cancel_transfer: { enabled: true, allow_during_ring: false },
        check_extension_status: { restrict_to_configured_extensions: true },
        hangup_call: { enabled: true, farewell_message: 'Goodbye.', policy: { mode: 'strict', markers: { end_call: ['custom marker'] } } },
        leave_voicemail: { enabled: true, mailboxes: { default: { name: 'Reception', extension: '100' } }, default_mailbox: 'default' },
        send_email_summary: { enabled: true, admin_email: 'admin@example.com', html_template: '<p>Existing custom template</p>' },
        request_transcript: { enabled: true, confirm_email: true },
        google_calendar: { enabled: true, calendars: {}, custom_availability: { working_days: [1, 2] } },
        microsoft_calendar: { enabled: true, accounts: {}, allow_caller_invitations: false, max_booking_duration_minutes: 240 },
        private_custom: { kind: 'custom', preserve: { nested: [0, false, 'x'] } },
        before: { kind: 'generic_http_lookup', phase: 'pre_call', enabled: true, url: 'https://example.com/before', method: 'GET', headers: { Authorization: 'Bearer ${CRM_KEY}' }, output_variables: { customer: 'name' } },
        after: { kind: 'generic_webhook', phase: 'post_call', enabled: true, is_global: true, url: 'https://example.com/after', method: 'POST', headers: {}, payload_template: '{"summary":{summary_json}}' },
    },
    in_call_tools: { lookup: { kind: 'in_call_http_lookup', phase: 'in_call', enabled: true, url: 'https://example.com/lookup', method: 'GET', headers: {}, description: 'Check stock', parameters: [], custom_field: 'retain' } },
    contexts: { sales: { tools: ['hangup_call'], pre_call_tools: ['before'], disable_global_post_call_tools: ['after'], tool_overrides: { leave_voicemail: { mailbox: 'default' } } } },
    mcp: { servers: { example: { command: 'existing-server' } } },
});

beforeEach(() => {
    vi.clearAllMocks();
    mocks.token = 'test-token';
    localStorage.clear();
    Object.assign(mocks.state, { restartRequired: false, applyRequired: false, recommendedApplyMethod: 'none', stateStale: false });
    mocks.load.mockResolvedValue({ config: fixture(), yamlError: null });
    mocks.refetch.mockResolvedValue(undefined);
    mocks.read.mockImplementation(async options => (await axios.get('/api/system/config-state', options)).data);
    mocks.confirm.mockResolvedValue(false);
    vi.mocked(axios.get).mockResolvedValue({ data: { tools: [], providers: [] } });
    vi.mocked(axios.post).mockImplementation(async url => ({ data: String(url).includes('templates/validate') ? {valid:true,issues:[],references:[],variables:[],example_body:'{}',preview:{}} : url === '/api/config/yaml' ? { recommended_apply_method: 'hot_reload' } : { tool_generation: 9 } }));
});

async function open(name: string) {
    await screen.findByRole('heading', { name: 'Tools' });
    fireEvent.click(screen.getByRole('button', { name: `Configure ${name}` }));
}

// HTTP draft validation is read-only; editing/cancelling must still never save
// configuration, apply a generation, or dispatch an actual HTTP test request.
function expectNoConfigurationWrites() {
    expect(vi.mocked(axios.post).mock.calls.filter(([url]) => url !== '/api/tools/http-templates/validate')).toEqual([]);
}
async function editFarewell() {
    await open('Hangup');
    fireEvent.change(screen.getByLabelText('Default Farewell Message'), { target: { value: 'See you soon.' } });
}
function postedConfig() {
    const call = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
    return yaml.load((call?.[1] as { content: string }).content) as ReturnType<typeof fixture>;
}

describe('ARI assisted destination setup', () => {
    async function stageDiscoveredDestination() {
        await open('Transfer & live agents');
        fireEvent.click(screen.getByRole('button', { name: 'Discover endpoints' }));
        fireEvent.click(await screen.findByRole('checkbox', { name: 'Select PJSIP/0012' }));
        fireEvent.click(screen.getByRole('button', { name: 'Review selected (1)' }));
        fireEvent.change(screen.getByLabelText('Description / label'), { target: { value: 'Sales team' } });
        fireEvent.click(screen.getByRole('button', { name: 'Add to configuration' }));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    }

    beforeEach(() => {
        vi.mocked(axios.get).mockImplementation(async url => ({
            data: url === '/api/system/ari/endpoints'
                ? { endpoints: [{ technology: 'PJSIP', resource: '0012', state: 'offline' }], discovered_at: '2026-10-20T10:00:00Z' }
                : { tools: [], providers: [] },
        }));
    });

    it('discovers, reviews, stages, saves/applies and reopens while preserving unrelated YAML and manual configuration', async () => {
        const { unmount } = render(<ToolsPage />);
        await stageDiscoveredDestination();
        expect(vi.mocked(axios.post).mock.calls.map(([url]) => url)).toEqual(['/api/tools/transfer-destinations/validate']);
        expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        const expected = fixture();
        (expected.tools.transfer.destinations as Record<string, unknown>).ext_0012 = { type: 'extension', target: '0012', description: 'Sales team', dialplan_context: 'from-internal', attended_allowed: false };
        expected.tools.hangup_call.farewell_message = 'See you soon.';
        expect(postedConfig()).toEqual(expected);
        expect(vi.mocked(axios.post).mock.calls.map(([url]) => url)).toEqual([
            '/api/tools/transfer-destinations/validate', '/api/config/yaml', '/api/system/containers/ai_engine/reload',
        ]);
        unmount();
        mocks.load.mockResolvedValue({ config: postedConfig(), yamlError: null });
        render(<ToolsPage />);
        await open('Transfer & live agents');
        expect(screen.getByText('ext_0012')).toBeInTheDocument();
        expect(screen.getByText('reception')).toBeInTheDocument();
        expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
    });

    it('supports discovery with transfer disabled and never enables it or creates Live Agents', async () => {
        const config = fixture();
        config.tools.transfer.enabled = false;
        mocks.load.mockResolvedValue({ config, yamlError: null });
        render(<ToolsPage />);
        await stageDiscoveredDestination();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        expect(postedConfig().tools.transfer.enabled).toBe(false);
        expect((postedConfig().tools as Record<string, unknown>).extensions).toBeUndefined();
        expect(postedConfig().tools.attended_transfer).toEqual(config.tools.attended_transfer);
    });

    it('retains staged destinations after save failure and distinguishes a saved but unapplied configuration', async () => {
        render(<ToolsPage />);
        await stageDiscoveredDestination();
        vi.mocked(axios.post).mockImplementation(async url => {
            if (url === '/api/config/yaml') throw new Error('save failed');
            return { data: {} };
        });
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText('Save outcome is unknown. Check saved configuration before retrying.');
        expect(screen.getByText('ext_0012')).toBeInTheDocument();
        expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
        vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/system/config-state' ? knownConfigState : { tools: [], providers: [] } }));
        fireEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
        await screen.findByText('Current saved configuration is active. Save any remaining edits.');
        vi.mocked(axios.get).mockResolvedValue({ data: { tools: [], providers: [] } });
        vi.mocked(axios.post).mockImplementation(async url => {
            if (url === '/api/system/containers/ai_engine/reload') throw new Error('apply failed');
            return { data: { recommended_apply_method: 'hot_reload' } };
        });
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText('Saved. Apply status is unknown. Refresh status before retrying.');
        expect(screen.getByText('ext_0012')).toBeInTheDocument();
    });
});

describe('Tools list and dedicated editors', () => {
    it('starts with a compact list and preserves the full config through editing, navigation and Save & Apply', async () => {
        render(<ToolsPage />);
        await screen.findByRole('heading', { name: 'Tools' });
        expect(screen.queryByRole('textbox', { name: 'Default Farewell Message' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        fireEvent.click(screen.getByRole('tab', { name: 'Pre-call' }));
        fireEvent.click(screen.getByRole('tab', { name: 'In-call' }));
        await open('Hangup');
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('See you soon.');
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        const expected = fixture();
        expected.tools.hangup_call.farewell_message = 'See you soon.';
        expect(postedConfig()).toEqual(expected);
        expect(vi.mocked(axios.post).mock.calls.map(([url]) => url)).toEqual(['/api/config/yaml', '/api/system/containers/ai_engine/reload']);
        expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
    });

    it('keeps every built-in editor reachable and makes catalog read-only', async () => {
        render(<ToolsPage />);
        for (const [name, control] of [
            ['Transfer & live agents', 'Transfer Tool'], ['Hangup', 'Hangup Call'], ['Voicemail', 'Leave Voicemail'],
            ['Email summary', 'Send Email Summary'], ['Transcript requests', 'Request Transcript'],
            ['Google Calendar', 'Google Calendar'], ['Microsoft Calendar', 'Microsoft Calendar'],
        ]) {
            await open(name);
            expect(screen.getByRole('checkbox', { name: control })).toBeVisible();
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
            fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        }
        fireEvent.click(screen.getByRole('button', { name: 'Tool defaults' }));
        expect(screen.getByRole('textbox', { name: 'Agent Name' })).toBeVisible();
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        fireEvent.click(screen.getByRole('tab', { name: 'Catalog' }));
        expect(screen.getByText(/^Read-only · every tool registered in the AI Engine/)).toBeVisible();
        expect(screen.getAllByRole('columnheader').map(cell => cell.textContent)).toEqual(['', 'Tool', 'Phase', 'Source', 'Params', 'Description']);
        expect(screen.queryByRole('button', { name: 'Save Changes' })).not.toBeInTheDocument();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it('searches configured tools and does not change hidden settings when opening advanced controls', async () => {
        render(<ToolsPage />);
        await screen.findByRole('heading', { name: 'Tools' });
        fireEvent.change(screen.getByRole('textbox', { name: 'Search tools' }), { target: { value: 'calendar' } });
        expect(screen.getByRole('button', { name: 'Configure Microsoft Calendar' })).toBeVisible();
        expect(screen.queryByRole('button', { name: 'Configure Hangup' })).not.toBeInTheDocument();
        fireEvent.change(screen.getByRole('textbox', { name: 'Search tools' }), { target: { value: '' } });
        await open('Transfer & live agents');
        const disclosure = screen.getByText('Advanced transfer settings — routing and timing').closest('details')!;
        expect(disclosure).not.toHaveAttribute('open');
        fireEvent.click(within(disclosure).getByText('Advanced transfer settings — routing and timing'));
        expect(screen.getByLabelText('Deferred Audio Drain Timeout (seconds)')).toHaveValue(19);
        expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it.each(['', 'example.com/lookup'])('stages inline HTTP edits and restores focus with search %s', async query => {
        const user = userEvent.setup();
        render(<ToolsPage />);
        fireEvent.change(await screen.findByRole('textbox', { name: 'Search tools' }), { target: { value: query } });
        await user.click(await screen.findByRole('button', { name: 'Configure lookup' }));
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        expect(screen.getByRole('heading', { name: 'Edit lookup' })).toHaveFocus();
        expect(screen.queryByRole('button', { name: 'Save Changes' })).not.toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('URL'), { target: { value: 'https://example.com/new-lookup' } });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Update tool' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Update tool' }));
        expect(screen.getByRole('button', { name: query ? '+ Add tool' : 'Configure lookup' })).toHaveFocus();
        expectNoConfigurationWrites();
        fireEvent.click(await screen.findByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        const saved = postedConfig();
        expect(saved.in_call_tools.lookup.url).toBe('https://example.com/new-lookup');
        expect(saved.in_call_tools.lookup.custom_field).toBe('retain');
        expect(saved.tools).toEqual(fixture().tools);
        expect(saved.contexts).toEqual(fixture().contexts);
    });

    it.each(['Cancel', 'Cancel and return to tools'])('discards an HTTP draft and restores focus with %s', async cancelLabel => {
        const user = userEvent.setup();
        render(<ToolsPage />);
        await user.click(await screen.findByRole('button', { name: 'Configure lookup' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/tools/http-templates/validate', expect.objectContaining({ phase: 'in_call' }), expect.anything()));
        fireEvent.change(screen.getByLabelText('URL'), { target: { value: 'https://example.com/discard' } });
        await user.click(screen.getByRole('button', { name: cancelLabel }));
        expect(screen.getByRole('button', { name: 'Configure lookup' })).toHaveFocus();
        fireEvent.click(screen.getByRole('button', { name: 'Configure lookup' }));
        expect(screen.getByLabelText('URL')).toHaveValue('https://example.com/lookup');
        expectNoConfigurationWrites();
    });

    it('restores focus to Add Tool when a new HTTP draft is cancelled', async () => {
        const user = userEvent.setup();
        render(<ToolsPage />);
        await user.click(await screen.findByRole('button', { name: '+ Add tool' }));
        expect(screen.getByRole('heading', { name: 'Add In-Call HTTP Tool' })).toHaveFocus();
        await user.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(screen.getByRole('button', { name: '+ Add tool' })).toHaveFocus();
        expectNoConfigurationWrites();
    });

    it('commits a blur-based transfer value before saving with the mouse', async () => {
        const user = userEvent.setup();
        render(<ToolsPage />);
        await open('Transfer & live agents');
        await user.click(screen.getByRole('button', { name: 'Show State Value Mapping' }));
        const free = screen.getByLabelText('Free');
        await user.clear(free);
        await user.type(free, 'NOT_INUSE CUSTOM_READY');
        await user.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        expect((postedConfig().tools.check_extension_status as unknown as { state_mapping: { free: string[] } }).state_mapping.free).toEqual(['NOT_INUSE', 'CUSTOM_READY']);
    });

    it('commits a buffered transfer value before saving with the keyboard', async () => {
        const user = userEvent.setup();
        render(<ToolsPage />);
        await open('Transfer & live agents');
        await user.click(screen.getByRole('button', { name: 'Show State Value Mapping' }));
        const free = screen.getByLabelText('Free');
        await user.clear(free);
        await user.type(free, 'NOT_INUSE CUSTOM_READY');
        await user.keyboard('{Control>}s{/Control}');
        await screen.findByText(/Applied as tool generation 9/);
        expect((postedConfig().tools.check_extension_status as unknown as { state_mapping: { free: string[] } }).state_mapping.free).toEqual(['NOT_INUSE', 'CUSTOM_READY']);
    });

    it.each([
        { scenario: 'discovered calendar', calendars: [{ id: 'calendar', name: 'Appointments', is_default_calendar: true }], expectedCalendar: 'operator-calendar' },
        { scenario: 'no discovered calendar', calendars: [], expectedCalendar: 'operator-calendar' },
    ])('keeps pending Microsoft draft edits across navigation with $scenario', async ({ calendars, expectedCalendar }) => {
        const config = fixture();
        config.tools.microsoft_calendar.accounts = { default: { tenant_id: 'tenant', client_id: 'client', timezone: 'UTC' } };
        mocks.load.mockResolvedValue({ config, yamlError: null });
        let finish!: (value: unknown) => void;
        const pending = new Promise(resolve => { finish = resolve; });
        vi.mocked(axios.post).mockImplementation(async url => ({ data: url.toString().endsWith('/device/start')
            ? { flow_id: 'test-flow', user_code: 'EXAMPLE', verification_uri: 'https://microsoft.com/devicelogin' }
            : url === '/api/config/yaml' ? { recommended_apply_method: 'hot_reload' } : { tool_generation: 9 } }));
        vi.mocked(axios.get).mockImplementation(async url => url.toString().includes('/device/status/') ? pending : { data: { tools: [], providers: [] } });
        render(<ToolsPage />);
        await open('Microsoft Calendar');
        fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
        await screen.findByText('Authorize Microsoft Calendar');
        fireEvent.change(screen.getByLabelText('Timezone'), { target: { value: 'Pacific/Auckland' } });
        fireEvent.change(screen.getByLabelText('Calendar ID'), { target: { value: 'operator-calendar' } });
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        await editFarewell();
        await act(async () => finish({ data: { status: 'success', result: { token_cache_path: '/app/project/secrets/test-cache.json', user_principal_name: 'test@example.com', calendars } } }));
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('See you soon.');
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        await open('Microsoft Calendar');
        expect(screen.getByLabelText('Signed-in user')).toHaveValue('test@example.com');
        expect(screen.getByLabelText('Timezone')).toHaveValue('Pacific/Auckland');
        expect(screen.getByLabelText('Calendar ID')).toHaveValue(expectedCalendar);
        expect(vi.mocked(axios.post).mock.calls.filter(([url]) => url.toString().endsWith('/device/start'))).toHaveLength(1);
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        expect(postedConfig().tools.hangup_call.farewell_message).toBe('See you soon.');
        expect(postedConfig().tools.microsoft_calendar.accounts).toMatchObject({ default: { timezone: 'Pacific/Auckland', calendar_id: expectedCalendar } });
    });

    it('merges Google verification autofill into the latest draft after changing editors', async () => {
        const config = fixture();
        config.tools.google_calendar.calendars = { office: { credentials_path: '/app/project/secrets/test.json', calendar_id: 'office@example.com', timezone: '' } };
        mocks.load.mockResolvedValue({ config, yamlError: null });
        let finish!: (value: unknown) => void;
        const pending = new Promise(resolve => { finish = resolve; });
        vi.mocked(axios.post).mockImplementation(async url => url.toString().endsWith('/office/verify') ? pending
            : { data: String(url).includes('templates/validate') ? {valid:true,issues:[],references:[],variables:[],example_body:'{}',preview:{}} : url === '/api/config/yaml' ? { recommended_apply_method: 'hot_reload' } : { tool_generation: 9 } });
        render(<ToolsPage />);
        await open('Google Calendar');
        fireEvent.click(screen.getByRole('button', { name: /Verify access/ }));
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        await editFarewell();
        await act(async () => finish({ data: { calendar_actual_timezone: 'UTC', calendar_summary: 'Office' } }));
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('See you soon.');
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        expect(postedConfig().tools.google_calendar.calendars).toEqual({ office: { credentials_path: '/app/project/secrets/test.json', calendar_id: 'office@example.com', timezone: 'UTC' } });
        expect(postedConfig().tools.hangup_call.farewell_message).toBe('See you soon.');
    });
});

describe('Tools persistence and apply outcomes', () => {
    it('preserves the immediate email-template save path and other staged tool edits', async () => {
        render(<ToolsPage />);
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        await open('Email summary');
        fireEvent.click(screen.getByRole('button', { name: 'Show Advanced Email Format' }));
        fireEvent.click(screen.getByRole('button', { name: 'Edit / Preview' }));
        const dialog = screen.getByRole('dialog');
        fireEvent.change(within(dialog).getByLabelText('Template source'), { target: { value: '<p>Updated template</p>' } });
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        expect(axios.post).toHaveBeenCalledTimes(1);
        expect(postedConfig().tools.send_email_summary.html_template).toBe('<p>Updated template</p>');
        expect(postedConfig().tools.hangup_call.farewell_message).toBe('See you soon.');
        expect(mocks.refetch).toHaveBeenCalled();
        await expect(JSON.stringify(vi.mocked(axios.post).mock.calls.map(([endpoint,body]) => ({endpoint,body})),null,2))
            .toMatchFileSnapshot('./__payloads__/ToolsPage.immediate.json');
    });

    it.each(['Pre-Call', 'Post-Call'])('preserves the other phases when updating a %s HTTP tool', async phase => {
        render(<ToolsPage />);
        await screen.findByRole('heading', { name: 'Tools' });
        fireEvent.click(screen.getByRole('tab', { name: phase==='Pre-Call'?'Pre-call':'Post-call' }));
        const key = phase === 'Pre-Call' ? 'before' : 'after';
        fireEvent.click(screen.getByRole('button', { name: `Configure ${key}` }));
        fireEvent.change(screen.getByLabelText('URL'), { target: { value: `https://example.com/new-${key}` } });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Update tool' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Update tool' }));
        fireEvent.click(await screen.findByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        const expected = fixture();
        expected.tools[key].url = `https://example.com/new-${key}`;
        expect(postedConfig()).toEqual(expected);
    });

    it('retains unsaved edits and never reloads after a save failure', async () => {
        vi.mocked(axios.post).mockRejectedValueOnce(new Error('Save failed'));
        render(<ToolsPage />);
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText('Save outcome is unknown. Check saved configuration before retrying.');
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('See you soon.');
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
        expect(axios.post).toHaveBeenCalledTimes(1);
    });

    it('distinguishes a persisted draft from a failed apply and refreshes pending status', async () => {
        vi.mocked(axios.post).mockImplementation(async url => {
            if (url === '/api/config/yaml') return { data: { recommended_apply_method: 'hot_reload' } };
            throw new Error('Engine unavailable');
        });
        render(<ToolsPage />);
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText('Saved. Apply status is unknown. Refresh status before retrying.');
        expect(mocks.read).toHaveBeenCalled();
        expect(screen.queryByText('Unsaved changes')).not.toBeInTheDocument();
    });

    it('does not report full success after a partial hot reload', async () => {
        vi.mocked(axios.post).mockImplementation(async url => ({ data: String(url).includes('templates/validate') ? {valid:true,issues:[],references:[],variables:[],example_body:'{}',preview:{}} : url === '/api/config/yaml' ? { recommended_apply_method: 'hot_reload' } : { restart_required: true } }));
        render(<ToolsPage />);
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText('Saved and partially applied. Restart the AI Engine to finish applying changes.');
        expect(screen.queryByText(/Applied as tool generation/)).not.toBeInTheDocument();
    });

    it.each(['none', 'restart'])('honors the backend %s apply plan without automatically restarting', async method => {
        vi.mocked(axios.post).mockResolvedValue({ data: { recommended_apply_method: method } });
        render(<ToolsPage />);
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(method === 'none' ? 'Saved. No apply action is required.' : 'Saved. A restart is required for these changes.');
        expect(axios.post).toHaveBeenCalledTimes(1);
    });

    it('keeps stale pending state visible and respects an active-call restart warning', async () => {
        Object.assign(mocks.state, { restartRequired: true, recommendedApplyMethod: 'restart', stateStale: true });
        vi.mocked(axios.post).mockResolvedValue({ data: { status: 'warning', message: 'One active call.' } });
        render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Restart AI Engine' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'Force Restart?', variant: 'destructive' })));
        expect(axios.post).toHaveBeenCalledTimes(1);
        expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/restart?force=false', {}, expect.anything());
        expect(screen.getByText(/Status refresh failed; showing the last known action/)).toBeVisible();
    });

    it('can retry applying saved changes without saving the config again', async () => {
        Object.assign(mocks.state, { applyRequired: true, recommendedApplyMethod: 'hot_reload' });
        render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        expect(axios.post).toHaveBeenCalledTimes(1);
        expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/reload', {}, expect.anything());
    });

    it('blocks editing after a load failure and supports retry', async () => {
        mocks.load.mockRejectedValueOnce(new Error('Network failure'));
        render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Retry loading tools' }));
        await screen.findByRole('heading', { name: 'Tools' });
        expect(mocks.load).toHaveBeenLastCalledWith(true);
        expect(axios.post).not.toHaveBeenCalled();
    });
});

describe('A2A setup', () => {
    const credential = '/app/project/secrets/providers/a2a-tool-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/api-key';
    it('creates a credential-backed A2A tool and saves/applies without changing HTTP tools', async () => {
        vi.mocked(axios.post).mockImplementation(async url => ({ data: url === '/api/tools/a2a/credentials' ? { bearer_token_file: credential } : url === '/api/tools/a2a/validate' ? { valid: true } : url === '/api/config/yaml' ? { recommended_apply_method: 'hot_reload' } : { tool_generation: 9 } }));
        render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: '+ Add tool' }));
        fireEvent.change(screen.getByLabelText('Tool type'), { target: { value: 'a2a_agent' } });
        fireEvent.change(screen.getByLabelText('Tool Name'), { target: { value: 'delegate' } });
        const setup=screen.getByText('Connect a remote A2A agent',{selector:'summary'}).closest('details');
        expect(setup?.querySelectorAll('li')).toHaveLength(6);
        expect(setup?.textContent).toContain('public Agent Card');
        fireEvent.change(screen.getByLabelText('Agent endpoint'), { target: { value: 'https://agent.example.com' } });
        fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'Research a caller request' } });
        fireEvent.change(screen.getByLabelText('Authentication'), { target: { value: 'token' } });
        fireEvent.change(screen.getByLabelText('Bearer token'), { target: { value: 'fixture-private-token' } });
        expect(screen.queryByRole('button', { name: 'Send test request' })).not.toBeInTheDocument();
        expect(screen.queryByLabelText('Global (all contexts)')).not.toBeInTheDocument();
        expect(screen.queryByLabelText('Generate AI Summary')).not.toBeInTheDocument();
        expect(screen.queryByText(/Test sends a real HTTP request/)).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Update tool' }));
        await screen.findByRole('button', { name: 'Configure delegate' });
        fireEvent.click(await screen.findByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        const saved = postedConfig();
        const a2a = (saved.in_call_tools as Record<string, unknown>).delegate;
        expect(a2a).toEqual({kind: 'a2a_agent', phase: 'in_call', enabled: true, agent_url: 'https://agent.example.com', description: 'Research a caller request', timeout_ms: 15000, bearer_token_file: credential});
        expect(saved.in_call_tools.lookup).toEqual(fixture().in_call_tools.lookup);
        expect(saved.tools).toEqual(fixture().tools);
        expect(JSON.stringify(saved)).not.toContain('fixture-private-token');
    });

    it('retains YAML extension fields and existing credentials on edit', async () => {
        let finishValidation!: (value: { data: { valid: boolean } }) => void;
        const validation = new Promise<{ data: { valid: boolean } }>(resolve => { finishValidation = resolve; });
        vi.mocked(axios.post).mockImplementation(async url => url === '/api/tools/a2a/validate'
            ? validation
            : { data: url === '/api/config/yaml' ? { recommended_apply_method: 'hot_reload' } : { tool_generation: 9 } });
        const cfg = {...fixture(), in_call_tools: {...fixture().in_call_tools, delegate: {kind: 'a2a_agent', agent_url: 'https://agent.example.com', bearer_token_env: 'OLD_TOKEN', extension: { keep: true }}}};
        mocks.load.mockResolvedValue({ config: cfg, yamlError: null });
        render(<ToolsPage />);
        await open('delegate');
        expect(screen.getByText(/Engine environment reference · OLD_TOKEN/)).toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Agent endpoint'), { target: { value: 'https://agent.example.com/v2' } });
        fireEvent.click(screen.getByRole('button', { name: 'Update tool' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/tools/a2a/validate', expect.anything()));
        expect(screen.queryByRole('button', { name: 'Save Changes' })).not.toBeInTheDocument();
        expect(vi.mocked(axios.post).mock.calls.some(([url]) => url === '/api/config/yaml')).toBe(false);
        await act(async () => { finishValidation({ data: { valid: true } }); });
        await screen.findByRole('button', { name: 'Configure delegate' });
        // The list returns before the parent finishes restoring its save bar.
        fireEvent.click(await screen.findByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
        expect((postedConfig().in_call_tools as Record<string, unknown>).delegate).toEqual({...cfg.in_call_tools.delegate, agent_url: 'https://agent.example.com/v2'});
    });

    it('keeps the editor open after validation fails', async () => {
        vi.mocked(axios.post).mockRejectedValue({response: {data: {detail: 'A2A agent_url is invalid'}}});
        render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: '+ Add tool' }));
        fireEvent.change(screen.getByLabelText('Tool type'), { target: { value: 'a2a_agent' } });
        fireEvent.change(screen.getByLabelText('Tool Name'), { target: { value: 'delegate' } });
        fireEvent.click(screen.getByRole('button', { name: 'Update tool' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('A2A agent_url is invalid');
        expect(screen.getByLabelText('Tool Name')).toHaveValue('delegate');
        expect(screen.queryByRole('button', { name: 'Configure delegate' })).not.toBeInTheDocument();
    });
});

it.each([true, false])('blocks A2A deletion while assigned or usage is unavailable (%s)', async assigned => {
    const cfg = {...fixture(), in_call_tools: {...fixture().in_call_tools, delegate: {kind: 'a2a_agent', agent_url: 'https://agent.example.com'}}};
    mocks.load.mockResolvedValue({ config: cfg, yamlError: null });
    vi.mocked(axios.get).mockImplementation(async url => {
        if (String(url).endsWith('/delegate/usage')) {
            if (!assigned) throw new Error('Offline');
            return {data: {agents: [{slug: 'sales', name: 'Sales'}]}};
        }
        return {data: {tools: [], providers: []}};
    });
    render(<ToolsPage />);
    fireEvent.click(await screen.findByRole('button', {name: 'Delete delegate'}));
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/tools/a2a/delegate/usage'));
    await act(async () => {});
    expect(mocks.confirm).not.toHaveBeenCalled();
    expect(screen.getByRole('button', {name: 'Configure delegate'})).toBeInTheDocument();
    expect(screen.getByRole('button', {name: 'Save Changes'})).toBeDisabled();
});

it('does not stage a cancelled A2A edit when validation finishes late', async () => {
    let finish: ((result: {data: {valid: boolean}}) => void) | undefined;
    vi.mocked(axios.post).mockImplementation(url => String(url).endsWith('/a2a/validate') ? new Promise(resolve => { finish = resolve; }) : Promise.resolve({data: {}}));
    render(<ToolsPage />);
    fireEvent.click(await screen.findByRole('button', {name: '+ Add tool'}));
    fireEvent.change(screen.getByLabelText('Tool type'), {target: {value: 'a2a_agent'}});
    fireEvent.change(screen.getByLabelText('Tool Name'), {target: {value: 'delegate'}});
    fireEvent.click(screen.getByRole('button', {name: 'Update tool'}));
    await waitFor(() => expect(finish).toBeDefined());
    fireEvent.click(screen.getByRole('button', {name: 'Cancel'}));
    await act(async () => { finish?.({data: {valid: true}}); });
    expect(screen.queryByRole('button', {name: 'Configure delegate'})).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name: 'Save Changes'})).toBeDisabled();
});

const knownConfigState = {
    engine_reachable: true, disk_config_valid: true, running_config_hash: 'synthetic-a', disk_config_hash: 'synthetic-a',
    restart_required: false, apply_required: false, recommended_apply_method: 'none',
};
const deferred = <T,>() => {
    let resolve!: (value: T) => void;
    let reject!: (error: Error) => void;
    const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
};

describe('Tools uncertain outcomes', () => {
    const loseReloadResponse = () => vi.mocked(axios.post).mockImplementation(async url => {
        if (url === '/api/config/yaml') return { data: { recommended_apply_method: 'hot_reload' } };
        if (url === '/api/system/containers/ai_engine/reload') throw new Error('Synthetic response lost after applying');
        return { data: {} };
    });
    const readState = (data: unknown) => vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/system/config-state' ? data : { tools: [], providers: [] } }));
    const submit = async () => {
        render(<ToolsPage />);
        await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    };

    it('recovers a lost reload response from engine truth without replaying Save or Apply', async () => {
        loseReloadResponse();
        readState(knownConfigState);
        await submit();
        await screen.findByText('Current saved configuration is active. Save any remaining edits.');
        expect(axios.post).toHaveBeenCalledTimes(2);
        expect(screen.queryByText(/previous tool generation remains active/)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Refresh status' })).not.toBeInTheDocument();
    });

    it.each([
        { name: 'pending apply', state: { ...knownConfigState, apply_required: true, disk_config_hash: 'synthetic-b' }, message: 'Current saved configuration still needs Apply.' },
        { name: 'restart', state: { ...knownConfigState, restart_required: true }, message: 'Current saved configuration requires an AI Engine restart.' },
    ])('reports authoritative $name without claiming full application', async ({ state, message }) => {
        loseReloadResponse();readState(state);await submit();
        await screen.findByText(message);
        expect(axios.post).toHaveBeenCalledTimes(2);
    });

    it.each([
        { ...knownConfigState, engine_reachable: false, running_config_hash: null, disk_config_hash: null },
        { ...knownConfigState, disk_config_valid: false },
        { ...knownConfigState, disk_config_hash: 'different' },
        { ...knownConfigState, apply_required: undefined },
    ])('keeps unavailable, invalid or inconsistent state unknown', async state => {
        loseReloadResponse();readState(state);await submit();
        await screen.findByRole('button', { name: 'Refresh status' });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh status' })).toBeEnabled());
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
        expect(screen.getByText('Saved. Apply status is unknown. Refresh status before retrying.')).toBeVisible();
        expect(axios.post).toHaveBeenCalledTimes(2);
    });

    it('recovers read-only after a failed status request and preserves edited drafts', async () => {
        loseReloadResponse();
        vi.mocked(axios.get).mockImplementation(async url => {
            if (url === '/api/system/config-state') throw new Error('Synthetic offline');
            return { data: { tools: [], providers: [] } };
        });
        await submit();
        await screen.findByRole('button', { name: 'Refresh status' });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh status' })).toBeEnabled());
        fireEvent.change(screen.getByLabelText('Default Farewell Message'), { target: { value: 'Keep this draft.' } });
        readState(knownConfigState);
        fireEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
        await screen.findByText('Current saved configuration is active. Save any remaining edits.');
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('Keep this draft.');
        expect(screen.getByText('Unsaved changes')).toBeInTheDocument();
        expect(axios.post).toHaveBeenCalledTimes(2);
    });

    it('does not infer a failed save from a lost save response or start a reload', async () => {
        vi.mocked(axios.post).mockRejectedValue(new Error('Synthetic lost save response'));
        await submit();
        await screen.findByText('Save outcome is unknown. Check saved configuration before retrying.');
        expect(screen.getByText('Unsaved changes')).toBeVisible();
        expect(axios.post).toHaveBeenCalledTimes(1);
        readState(knownConfigState);
        fireEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
        await screen.findByText('Current saved configuration is active. Save any remaining edits.');
        expect(screen.getByText('Unsaved changes')).toBeVisible();
        expect(axios.post).toHaveBeenCalledTimes(1);
    });

    it('cancels a late recovery read when leaving and does not update a new page', async () => {
        const pending = deferred<{ data: unknown }>();
        let signal: AbortSignal | undefined;
        loseReloadResponse();
        vi.mocked(axios.get).mockImplementation(async (url, options) => {
            if (url === '/api/system/config-state') { signal = options?.signal as AbortSignal; return pending.promise; }
            return { data: { tools: [], providers: [] } };
        });
        const first = render(<ToolsPage />);await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByRole('button', { name: 'Checking status…' });
        first.unmount();expect(signal?.aborted).toBe(true);
        readState(knownConfigState);render(<ToolsPage />);
        await screen.findByRole('heading', { name: 'Tools' });
        await act(async () => { pending.resolve({ data: knownConfigState }); });
        expect(screen.queryByText('Current saved configuration is active. Save any remaining edits.')).not.toBeInTheDocument();
    });

    it('cancels recovery on authentication changes and ignores the old result', async () => {
        const pending = deferred<{ data: unknown }>();
        let signal: AbortSignal | undefined;
        loseReloadResponse();
        vi.mocked(axios.get).mockImplementation(async (url, options) => {
            if (url === '/api/system/config-state') { signal = options?.signal as AbortSignal; return pending.promise; }
            return { data: { tools: [], providers: [] } };
        });
        const view = render(<ToolsPage />);await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByRole('button', { name: 'Checking status…' });
        mocks.token = 'new-authentication';view.rerender(<ToolsPage />);
        expect(signal?.aborted).toBe(true);
        await act(async () => { pending.resolve({ data: knownConfigState }); });
        expect(screen.queryByText('Current saved configuration is active. Save any remaining edits.')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Checking status…' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Refresh status' })).toBeEnabled();
    });

    it.each(['success', 'failure'])('keeps the save guard across token changes until an outstanding request settles (%s)', async outcome => {
        const pending = deferred<{ data: unknown }>();
        vi.mocked(axios.post).mockReturnValueOnce(pending.promise);
        const view = render(<ToolsPage />);await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        mocks.token = 'new-authentication';view.rerender(<ToolsPage />);
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        expect(axios.post).toHaveBeenCalledTimes(1);
        await act(async () => {
            if (outcome === 'success') pending.resolve({ data: { recommended_apply_method: 'hot_reload' } });
            else pending.reject(new Error('Synthetic lost response'));
        });
        expect(axios.post).toHaveBeenCalledTimes(1);
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
        readState(knownConfigState);
        fireEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
        await screen.findByText('Current saved configuration is active. Save any remaining edits.');
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled();
        expect(axios.post).toHaveBeenCalledTimes(1);
    });

    it('keeps local validation failures retryable without engine status or server requests', async () => {
        const config = fixture();config.tools.transfer.deferred_audio_drain_timeout_sec = Number.NaN;
        mocks.load.mockResolvedValue({ config, yamlError: null });
        render(<ToolsPage />);await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText('Configuration was not saved. Correct validation errors and retry.');
        expect(axios.post).not.toHaveBeenCalled();
        expect(vi.mocked(axios.get).mock.calls.some(([url]) => url === '/api/system/config-state')).toBe(false);
        expect(screen.queryByRole('button', { name: 'Refresh status' })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled();
        fireEvent.click(screen.getByRole('button', { name: 'Back to tools' }));
        await open('Transfer & live agents');
        fireEvent.change(screen.getByLabelText('Deferred Audio Drain Timeout (seconds)'), { target: { value: '10' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await screen.findByText(/Applied as tool generation 9/);
    });

    it('does not force-restart after authentication changes during confirmation', async () => {
        Object.assign(mocks.state, { restartRequired: true, recommendedApplyMethod: 'restart' });
        const consent = deferred<boolean>();mocks.confirm.mockReturnValueOnce(consent.promise);
        vi.mocked(axios.post).mockResolvedValue({ data: { status: 'warning', message: 'Synthetic active-call guard' } });
        const view = render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Restart AI Engine' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalled());
        mocks.token = 'new-authentication';view.rerender(<ToolsPage />);
        expect(screen.getByRole('button', { name: 'Restarting...' })).toBeDisabled();
        await act(async () => { consent.resolve(true); });
        expect(axios.post).toHaveBeenCalledTimes(1);
        expect(screen.getByRole('button', { name: 'Refresh status' })).toBeEnabled();
    });

    it('reconciles a lost standalone Apply response without re-saving or retrying Apply', async () => {
        Object.assign(mocks.state, { applyRequired: true, recommendedApplyMethod: 'hot_reload' });
        loseReloadResponse();readState(knownConfigState);
        render(<ToolsPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
        await screen.findByText('Current saved configuration is active. Save any remaining edits.');
        expect(axios.post).toHaveBeenCalledTimes(1);
        expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/reload', {}, expect.anything());
    });

    it('lets an accepted save finish after navigation without starting a reload', async () => {
        const pending = deferred<{ data: unknown }>();
        vi.mocked(axios.post).mockReturnValueOnce(pending.promise);
        const first = render(<ToolsPage />);await editFarewell();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        first.unmount();
        await act(async () => { pending.resolve({ data: { recommended_apply_method: 'hot_reload' } }); });
        expect(axios.post).toHaveBeenCalledTimes(1);
    });
});

it('matches the captured Tools configuration and reload requests', async () => {
    render(<ToolsPage />);
    await editFarewell();
    fireEvent.click(screen.getByRole('button',{name:/save & apply|save changes/i}));
    await screen.findByText(/Applied as tool generation 9/);
    await expect(JSON.stringify(vi.mocked(axios.post).mock.calls.map(([endpoint,body])=>({endpoint,body})),null,2))
        .toMatchFileSnapshot('./__payloads__/ToolsPage.json');
});

describe('Tools shared read cache and Save Changes',()=>{
    it('renders a cold skeleton, reuses a warm config and catalog, and keeps an edited field during failed or successful revalidation',async()=>{
        const {QueryStore,QueryContext}=await import('../lib/query');
        const store=new QueryStore();
        let loaded!: (s:any)=>void;
        mocks.load.mockImplementationOnce(()=>new Promise(resolve=>{loaded=resolve;}));
        const mount=()=>render(<QueryContext.Provider value={store}><ToolsPage/></QueryContext.Provider>);
        const first=mount();
        expect(screen.getByRole('status')).toHaveTextContent('Loading');
        await waitFor(()=>expect(loaded).toBeTypeOf('function'));
        await act(async()=>loaded({config:fixture(),yamlError:null}));
        await screen.findByRole('heading',{name:'Tools'});
        first.unmount();
        mount();
        expect(screen.getByRole('heading',{name:'Tools'})).toBeInTheDocument();
        expect(mocks.load).toHaveBeenCalledTimes(1);
        expect(vi.mocked(axios.get).mock.calls.filter(([url])=>url==='/api/tools/catalog')).toHaveLength(1);
        await editFarewell();
        const saved=fixture();
        saved.tools.hangup_call.farewell_message='Updated elsewhere.';
        mocks.load.mockRejectedValueOnce(new Error('private request detail'));
        await act(async()=>store.invalidate(['tools']));
        expect(await screen.findByText(/could not refresh.*configuration/i)).toBeVisible();
        expect(screen.queryByText('private request detail')).not.toBeInTheDocument();
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('See you soon.');
        mocks.load.mockResolvedValueOnce({config:saved,yamlError:null});
        fireEvent.click(screen.getByRole('button',{name:/retry loading tools/i}));
        await waitFor(()=>expect(mocks.load).toHaveBeenCalledTimes(3));
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('See you soon.');
        expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
        fireEvent.click(screen.getByRole('button',{name:'Reset'}));
        expect(screen.getByLabelText('Default Farewell Message')).toHaveValue('Updated elsewhere.');
    });
});

it('saves caller policy through the Tools document without changing tool permissions', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/agents'
        ? [{ slug: 'desk' }] : { tools: [{ name: 'lamp', description: 'Light' }] } }));
    render(<ToolsPage />);
    const summary = await screen.findByText('Caller verification');
    const panel = within(summary.closest('details')!);
    fireEvent.click(summary);
    const enabled = await panel.findByLabelText('Allow verification when connected');
    expect(enabled).not.toBeChecked();
    expect(panel.getByText(/No live verifier/)).toBeVisible();
    fireEvent.click(enabled);
    fireEvent.click(panel.getByLabelText(/Allow callers to enroll/));
    await panel.findByRole('option', { name: 'desk' });
    for (const [label, value] of [['Global requirement', 'either'], ['Agent restriction', 'desk'],
        ['Agent method', 'pin'], ['Tool restriction', 'lamp'], ['Tool method', 'external'],
        ['Challenge timeout', '15']]) {
        fireEvent.change(panel.getByLabelText(label), { target: { value } });
    }
    expect(panel.getByText('Protected actions blocked')).toBeVisible();
    expectNoConfigurationWrites();
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(postedConfig()).toMatchObject({
        caller_verification: { enabled: true, default: 'either', agents: { desk: 'pin' },
            tools: { lamp: 'external' }, ttl_seconds: 300, challenge_seconds: 15, allow_preference_enrollment: true },
        contexts: fixture().contexts, in_call_tools: fixture().in_call_tools,
    }));
});

it('keeps unavailable targets and custom limits until an operator removes the exact rule', async () => {
    mocks.load.mockResolvedValue({ config: { ...fixture(), caller_verification: {
        agents: { former: 'pin' }, tools: { missing: 'either' }, ttl_seconds: 45,
    } }, yamlError: null });
    render(<ToolsPage />);
    fireEvent.click(await screen.findByText('Caller verification'));
    await screen.findByText(/Agent list unavailable/);
    expect(screen.getByLabelText('Verification lifetime')).toHaveValue('45');
    fireEvent.click(screen.getByRole('button', { name: 'Remove Tool rule for missing' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(postedConfig()).toHaveProperty('caller_verification.tools', {}));
    expect(postedConfig()).toHaveProperty('caller_verification.agents', { former: 'pin' });
});

it('stops before apply when another editor changed caller verification', async () => {
    const base = { tools: { lamp: 'pin' } };
    mocks.load.mockResolvedValue({ config: { ...fixture(), caller_verification: base }, yamlError: null });
    vi.mocked(axios.post).mockImplementation(async (url) => {
        if (url === '/api/config/yaml') throw { response: { status: 409,
            data: { detail: 'Caller verification changed. Reload settings before saving.' } } };
        return { data: {} };
    });
    render(<ToolsPage />);
    fireEvent.click(await screen.findByText('Caller verification'));
    fireEvent.click(await screen.findByRole('button', { name: 'Remove Tool rule for lamp' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await screen.findByText(/The saved configuration changed/);
    const sent = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
    expect(sent?.[1]).toHaveProperty('caller_policy_base', base);
    expect(vi.mocked(axios.post).mock.calls.some(([url]) => String(url).includes('reload'))).toBe(false);
});

it('does not claim that an overwritten policy applied and excludes unsupported Agent names', async () => {
    const longSlug = 'a'.repeat(65);
    vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/agents' ? [{ slug: longSlug }] : { tools: [] } }));
    vi.mocked(axios.post).mockImplementation(async url => ({ data: url === '/api/config/yaml'
        ? { recommended_apply_method: 'hot_reload', caller_policy_revision: 'first' }
        : { tool_generation: 9, caller_policy_revision: 'second' } }));
    render(<ToolsPage />);
    fireEvent.click(await screen.findByText('Caller verification'));
    expect(await screen.findByRole('option', { name: longSlug + ' (unsupported identifier)' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Global requirement'), { target: { value: 'pin' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await screen.findByText(/Caller verification is unconfirmed/);
    expect(screen.queryByText(/Applied as tool generation/)).toBeNull();
});

it('checks engine confirmation after a restart even if general configuration hashes match', async () => {
    Object.assign(mocks.state, { restartRequired: true, recommendedApplyMethod: 'restart' });
    mocks.read.mockResolvedValueOnce({ ...knownConfigState, caller_policy_confirmed: false });
    render(<ToolsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Restart AI Engine' }));
    await screen.findByText(/Caller verification is unconfirmed/);
});

it('distinguishes a standalone reload after navigation from confirmation of an earlier edit', async () => {
    Object.assign(mocks.state, { applyRequired: true, recommendedApplyMethod: 'hot_reload' });
    vi.mocked(axios.post).mockResolvedValue({data: {caller_policy_revision: 'later', tool_generation: 12}});
    render(<ToolsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Apply Changes' }));
    await screen.findByText(/latest shared configuration/);
    expect(screen.queryByText(/Applied as tool generation/)).toBeNull();
});

it('preserves the pending restart warning for a confirmed partial application', async () => {
    vi.mocked(axios.post).mockImplementation(async url => ({data: url === '/api/config/yaml'
        ? {recommended_apply_method: 'hot_reload', caller_policy_revision: 'same'}
        : {restart_required: true, caller_policy_revision: 'same'}}));
    render(<ToolsPage />);
    fireEvent.click(await screen.findByText('Caller verification'));
    fireEvent.change(await screen.findByLabelText('Global requirement'), {target: {value: 'either'}});
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await screen.findByText(/Saved and partially applied/);
    expect(screen.queryByText(/Caller verification is unconfirmed/)).toBeNull();
});

it('drops the previous receipt when Reset adopts another editor’s policy', async () => {
    const { QueryStore, QueryContext } = await import('../lib/query');
    const store = new QueryStore();
    const original = { ...fixture(), caller_verification: { default: 'pin' } };
    mocks.load.mockResolvedValue({ config: original, yamlError: null });
    Object.assign(mocks.state, { applyRequired: true, recommendedApplyMethod: 'hot_reload' });
    vi.mocked(axios.post).mockImplementation(async url => ({data: url === '/api/config/yaml'
        ? {recommended_apply_method: 'restart', caller_policy_revision: 'first'}
        : {caller_policy_revision: 'second', tool_generation: 12}}));
    render(<QueryContext.Provider value={store}><ToolsPage/></QueryContext.Provider>);
    fireEvent.click(await screen.findByText('Caller verification'));
    const select = await screen.findByLabelText('Global requirement');
    fireEvent.change(select, {target: {value: 'either'}});
    mocks.load.mockImplementation(async () => ({config: postedConfig(), yamlError: null}));
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await screen.findByText('Saved. A restart is required for these changes.');
    await waitFor(() => expect(select).toBeEnabled());
    fireEvent.change(select, {target: {value: 'none'}});
    mocks.load.mockResolvedValue({config: { ...fixture(), caller_verification: {default: 'external'} }, yamlError: null});
    await act(async () => store.invalidate(['tools']));
    await screen.findByText(/The saved configuration changed/);
    fireEvent.click(screen.getByRole('button', {name: 'Reset'}));
    expect(select).toHaveValue('external');
    fireEvent.click(screen.getByRole('button', {name: 'Apply Changes'}));
    await screen.findByText(/latest shared configuration/);
    expect(screen.queryByText(/Caller verification is unconfirmed/)).toBeNull();
});
