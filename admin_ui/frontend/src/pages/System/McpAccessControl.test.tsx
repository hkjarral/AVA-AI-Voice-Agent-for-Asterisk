// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen,cleanup,waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
import ApiTokensCard from './ApiTokensCard';

vi.mock('axios', () => ({ default: { get:vi.fn(), put:vi.fn(), isAxiosError:vi.fn() } }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });
let enabled = false;
beforeEach(() => {
    enabled = false;
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url === '/api/users/mcp-server' ? {enabled} : {tokens:[], scopes:['mcp','calls.read']},
    }));
});
it('requires an explicit switch, and sends the setting last seen by the administrator', async () => {
    const user = userEvent.setup();
    vi.mocked(axios.put).mockResolvedValue({data:{enabled:true}});
    render(<ApiTokensCard/>);
    const toggle = await screen.findByRole('switch', {name:'Enable MCP server'});
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    expect(axios.put).toHaveBeenCalledWith('/api/users/mcp-server', {enabled:true, expected:false});
    expect(toggle).toBeChecked();
    await user.click(screen.getByRole('button',{name:'Create token'}));
    expect(screen.getByLabelText('Connect through MCP')).toBeInTheDocument();
});
it('reloads the actual setting after a conflicting write', async () => {
    const user = userEvent.setup();
    vi.mocked(axios.put).mockImplementation(async () => { enabled=true; throw {response:{status:409}}; });
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    render(<ApiTokensCard/>);
    const toggle = await screen.findByRole('switch', {name:'Enable MCP server'});
    await waitFor(() => expect(toggle).toBeEnabled());
    await user.click(toggle);
    expect(await screen.findByText(/another administrator changed/i)).toBeVisible();
    expect(toggle).toBeChecked();
});

it('shows and copies the full client URL independently of the settings page', async () => {
    const user = userEvent.setup();
    render(<ApiTokensCard/>);
    await screen.findByRole('switch', {name:'Enable MCP server'});
    const url = window.location.origin + '/api/v1/mcp';
    expect(screen.getByDisplayValue(url)).toBeVisible();
    await user.click(screen.getByRole('button',{name:'Copy MCP URL'}));
    expect(await navigator.clipboard.readText()).toBe(url);
});
