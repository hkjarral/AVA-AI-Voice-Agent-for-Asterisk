// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import yaml from 'js-yaml';
import MCPPage from './MCPPage';
const f=vi.hoisted(()=>({config:{} as Record<string,any>,load:vi.fn(),confirm:vi.fn()}));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:f.confirm})}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:f.config,yamlError:null}),loadConfigYaml:f.load}));
beforeEach(()=>{vi.resetAllMocks();f.config={unrelated:{keep:true},mcp:{enabled:true,servers:{weather:{enabled:true,transport:'stdio',command:['python3','weather.py'],cwd:'/app',env:{TOKEN:'${WEATHER_TOKEN}'},defaults:{timeout_ms:12000,slow_response_threshold_ms:500,slow_response_message:'Checking'},restart:{enabled:true,max_restarts:3,backoff_ms:2000},tools:[{name:'forecast',expose_as:'weather_forecast',speech_field:'answer'}]}}}};f.load.mockResolvedValue({config:f.config,yamlError:null});f.confirm.mockResolvedValue(true);vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/agents'?[]:{enabled:true,servers:{weather:{up:false,last_error:'Not connected',registered_tools:[],discovered_tools:[]}}}}));vi.mocked(axios.post).mockResolvedValue({data:{}});});
function open(){render(<MemoryRouter><MCPPage/></MemoryRouter>);}
it('retains the complete existing server form and saves through YAML then reload',async()=>{open();fireEvent.click(await screen.findByRole('button',{name:'Edit'}));const dialog=screen.getByRole('dialog',{name:'Edit MCP Server: weather'});for(const label of ['Server ID','Command Executable','Command Arguments','Working Directory (optional)','Timeout (ms)','Slow Threshold (ms)','Slow Message'])expect(within(dialog).getByLabelText(label)).toBeVisible();expect(within(dialog).getByRole('checkbox',{name:'Enable server'})).toBeChecked();expect(within(dialog).getByRole('checkbox',{name:'Restart server on crash'})).toBeChecked();expect(within(dialog).getByDisplayValue('${WEATHER_TOKEN}')).toBeVisible();expect(within(dialog).getByDisplayValue('weather_forecast')).toBeVisible();fireEvent.change(within(dialog).getByLabelText('Command Arguments'),{target:{value:'new-weather.py --safe'}});fireEvent.click(within(dialog).getByRole('button',{name:'Save Server'}));expect(screen.queryByRole('dialog')).toBeNull();expect(axios.post).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/reload'));const body=vi.mocked(axios.post).mock.calls.find(([url])=>url==='/api/config/yaml')![1] as {content:string};expect(yaml.load(body.content)).toEqual({...f.config,mcp:{...f.config.mcp,servers:{weather:{...f.config.mcp.servers.weather,command:['python3','new-weather.py','--safe']}}}});});
it('shows returned failure evidence and does not invent an engine attempt timestamp',async()=>{open();expect(await screen.findByText('Not responding')).toBeVisible();expect(screen.getByText(/Last engine attempt: unavailable.*Not connected/)).toBeVisible();expect(screen.getAllByText(/^Checked \d+s ago$/)[0]).toBeVisible();expect(screen.getByText(/Defined in YAML · 1 · 0 connected · 1 not responding · status checked/)).toBeVisible();expect(screen.queryAllByRole('button',{name:/help/i})).toHaveLength(0);});
it('shows a disabled server as disabled, not as not responding',async()=>{f.config.mcp.servers.weather.enabled=false;open();expect(await screen.findByText('Disabled')).toBeVisible();expect(await screen.findByText(/0 connected · 0 not responding · status checked/)).toBeVisible();expect(screen.queryByText('Not responding')).toBeNull();});
it('uses the required delete confirmation and stages deletion until saved',async()=>{open();fireEvent.click(await screen.findByLabelText('More actions for weather'));fireEvent.click(screen.getByRole('button',{name:'Delete server weather from config'}));await waitFor(()=>expect(f.confirm).toHaveBeenCalledWith(expect.objectContaining({title:'Delete this MCP server?',description:'Its tools are removed from every agent. Saving reloads the AI Engine.'})));await waitFor(()=>expect(screen.queryByRole('heading',{name:'weather'})).toBeNull());expect(axios.post).not.toHaveBeenCalled();});
it('shows a configured HTTP URL without revealing URL credentials or adding a transport editor',async()=>{f.config.mcp.servers={remote:{enabled:true,transport:'streamable_http',url:'https://private:secret@example.invalid/mcp?api_key=hidden',command:[]}};open();expect(await screen.findByRole('heading',{name:'remote'})).toBeVisible();expect(screen.getByText('https://example.invalid/mcp')).toBeVisible();expect(screen.queryByText(/private:secret|api_key=hidden/)).toBeNull();fireEvent.click(screen.getByRole('button',{name:'Edit'}));expect(screen.getByRole('dialog',{name:'Edit MCP Server: remote'})).toBeVisible();expect(screen.queryByRole('combobox',{name:/Transport/})).toBeNull();});

it('keeps a live connection visible when the server is disabled in configuration', async () => {
    f.config.mcp.servers.weather.enabled = false;
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url === '/api/agents' ? [] : {
            enabled: true,
            servers: { weather: { up: true, registered_tools: [], discovered_tools: [] } },
        },
    }));
    open();
    expect(await screen.findByText('Connected')).toBeVisible();
    expect(screen.getByText('Disabled')).toBeVisible();
    expect(screen.getByText(/1 connected · 0 not responding · status checked/)).toBeVisible();
    expect(screen.queryByText('Not responding')).toBeNull();
});
