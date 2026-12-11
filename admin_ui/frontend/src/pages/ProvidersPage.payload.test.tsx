// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {createMemoryRouter, MemoryRouter, RouterProvider} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {load as parseYaml} from 'js-yaml';
import {QueryContext, QueryStore} from '../lib/query';
import Page from './ProvidersPage';
import SettingsNavigationGuard from '../components/SettingsNavigationGuard';
import golden from './__payloads__/ProvidersPage.json';
import referenceErrors from './__payloads__/referenceErrors.json';
vi.mock('../auth/AuthContext',()=>({useAuth:()=>({user:null,token:null})}));
const mock=vi.hoisted(()=>({config:{} as Record<string,any>,read:vi.fn()}));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:async()=>true})}));
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config}),loadConfigYaml:mock.read}));
beforeEach(()=>{
    vi.clearAllMocks();mock.read.mockImplementation(async()=>({config:mock.config,yamlError:null}));mock.config={providers:{fixture:{type:'openai_realtime',enabled:true,capabilities:['stt','llm','tts']}}};
    vi.mocked(axios.get).mockResolvedValue({data:{}});vi.mocked(axios.post).mockResolvedValue({data:{}});
});
async function edit() {
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Settings for fixture'}));
    const dialog=await screen.findByRole('region', {name:/Edit Provider:/});
    fireEvent.change(within(dialog).getByPlaceholderText('Acme OpenAI Realtime'),{target:{value:'Front desk'}});
    fireEvent.click(within(dialog).getByRole('tab',{name:'Models & voice'}));
    return dialog;
}
it('preserves the original edit endpoint and YAML request body',async()=>{
    const dialog=await edit();
    fireEvent.click(within(dialog).getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalled());
    expect(axios.post).toHaveBeenCalledWith(golden.endpoint,golden.body);
});

it('keeps the draft and declines a stale whole-document write',async()=>{
    await edit();
    mock.config={...mock.config,operator_note:'concurrent update'};
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(screen.getByRole('alert').textContent).toMatch(/configuration changed/i));
    expect(axios.post).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue('Front desk')).toBeTruthy();
});

it('opens a modular provider draft from the modular directory', async () => {
    render(<MemoryRouter initialEntries={['/providers?tab=modular']}><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', {name: '+ Add provider'}));
    const dialog = await screen.findByRole('dialog', {name: 'Add Provider'});
    expect(within(dialog).getByRole('option', {name: 'Select capability...'})).toBeInTheDocument();
});

it.each([
    ['stt', 'deepgram', 'Deepgram Nova'],
    ['llm', 'local', 'Local AI Server (WebSocket)'],
])('preserves a modular %s role through draft key edits for types that also support full agents', async (capability, type, label) => {
    mock.config.providers.local_stt = {type: 'local', capabilities: ['stt']};
    mock.config.providers.local = {type: 'local', capabilities: ['stt', 'llm', 'tts']};
    render(<MemoryRouter initialEntries={['/providers?tab=modular']}><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', {name: '+ Add provider'}));
    const dialog = await screen.findByRole('dialog', {name: 'Add Provider'});
    fireEvent.change(within(dialog).getByPlaceholderText('acme_google_live'), {target: {value: 'desk'}});
    fireEvent.change(within(dialog).getByRole('option', {name: 'Select capability...'}).closest('select')!, {target: {value: capability}});
    fireEvent.change(within(dialog).getByRole('option', {name: label}).closest('select')!, {target: {value: type}});
    expect(within(dialog).getByRole('option', {name: 'Select capability...'}).closest('select')).toHaveValue(capability);
    expect(within(dialog).queryByRole('option', {name: 'OpenAI Realtime'})).toBeNull();
    fireEvent.change(within(dialog).getByPlaceholderText('acme_google_live'), {target: {value: 'renamed'}});
    expect(within(dialog).getByRole('option', {name: 'Select capability...'}).closest('select')).toHaveValue(capability);
    expect(within(dialog).queryByRole('option', {name: 'OpenAI Realtime'})).toBeNull();
    fireEvent.click(within(dialog).getByRole('button', {name: 'Create provider'}));

    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/yaml', expect.any(Object)));
    const [, request] = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml')!;
    const saved = parseYaml((request as {content: string}).content) as {providers: Record<string, unknown>};
    expect(saved.providers[`renamed_${capability}`]).toMatchObject({type, capabilities: [capability]});
    expect(saved.providers.fixture).toEqual(mock.config.providers.fixture);
    expect(saved.providers.local_stt).toEqual(mock.config.providers.local_stt);
    expect(saved.providers.local).toEqual(mock.config.providers.local);
    expect(saved.providers.desk).toBeUndefined();
    expect(saved.providers.renamed).toBeUndefined();
    expect(saved.providers[`desk_${capability}`]).toBeUndefined();
});

it.each([false, true])('keeps the Local full-agent singleton independent of modular entries (existing full agent: %s)', async (hasFullAgent) => {
    vi.mocked(axios.get).mockImplementation(async (url) => ({data: url === '/api/local-ai/models' ? {stt: {}, tts: {}, llm: []} : {}}));
    mock.config.providers.local_stt = {type: 'local', capabilities: ['stt']};
    if (hasFullAgent) mock.config.providers.local = {type: 'full', capabilities: ['stt', 'llm', 'tts']};
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', {name: '+ Add provider'}));
    const dialog = await screen.findByRole('dialog', {name: 'Add Provider'});
    fireEvent.change(within(dialog).getByPlaceholderText('acme_google_live'), {target: {value: 'desk'}});
    fireEvent.change(within(dialog).getByRole('option', {name: 'Local'}).closest('select')!, {target: {value: 'local'}});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Create provider'}));

    if (hasFullAgent) {
        await waitFor(() => expect(document.body.textContent).toContain('Only one local full-agent provider can be configured.'));
        expect(axios.post).not.toHaveBeenCalled();
    } else {
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/yaml', expect.any(Object)));
        const [, request] = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml')!;
        const saved = parseYaml((request as {content: string}).content) as {providers: Record<string, unknown>};
        expect(saved.providers.desk).toMatchObject({type: 'local', capabilities: ['stt', 'llm', 'tts']});
        expect(saved.providers.local_stt).toEqual(mock.config.providers.local_stt);
    }
});

it('retains an independent create action and a labelled dialog',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'+ Add provider'}));
    const dialog=await screen.findByRole('dialog',{name:'Add Provider'});
    expect(within(dialog).getByRole('button',{name:'Create provider'})).toBeTruthy();
    expect(within(dialog).queryByRole('button',{name:'Save Changes'})).toBeNull();
});

it('renders cached records immediately and retains them if a background refresh fails',async()=>{
    const store=new QueryStore();
    const view=<QueryContext.Provider value={store}><MemoryRouter><Page/></MemoryRouter></QueryContext.Provider>;
    const label='Settings for fixture';
    const first=render(view);
    await screen.findByRole('button',{name:label});
    first.unmount();
    mock.read.mockRejectedValueOnce(new Error('offline'));
    render(view);
    expect(screen.getByRole('button',{name:label})).toBeTruthy();
    expect(screen.queryByLabelText('Loading configuration…')).toBeNull();
    expect((await screen.findByRole('alert')).textContent).toMatch(/refresh/i);
    expect(screen.getByRole('button',{name:label})).toBeTruthy();
    expect(mock.read).toHaveBeenCalledTimes(2);
});

it('hides unused provider text, keeps inherited text editable and links the agents that use it',async()=>{
    mock.config.providers.fixture={...mock.config.providers.fixture,greeting:'Inherited hello',instructions:'Old instructions'};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/config/state?section=deprecations'?{
        deprecations:['providers.fixture.instructions'],usage:{'providers.fixture.greeting':[{slug:'desk',display_name:'Front desk agent'}]},agent_text:{},unmanaged_routes:false,
    }:{}}));
    const dialog=await edit();
    expect(within(dialog).getByDisplayValue('Inherited hello')).toBeTruthy();
    expect(within(dialog).queryByDisplayValue('Old instructions')).toBeNull();
    expect(await within(dialog).findByRole('link',{name:'Front desk agent'})).toHaveAttribute('href','/agents/desk/edit?section=conversation');
    expect(within(dialog).getByText(/providers\.fixture\.instructions/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalled());
    const write=vi.mocked(axios.post).mock.calls[0][1] as {content:string;preserve_agent_text:boolean};
    expect(write.preserve_agent_text).toBe(true);expect(write.content).toContain('Inherited hello');expect(write.content).not.toContain('Old instructions');
});

it.each(['openai_realtime','deepgram','grok','google_live','local'])('keeps obsolete persona text out of the %s editor',async name=>{
    mock.config.providers={[name]:{type:name,enabled:true,capabilities:['stt','llm','tts'],greeting:'unused greeting',instructions:'unused prompt'}};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.includes('section=deprecations') ? {deprecations:['providers.'+name+'.greeting','providers.'+name+'.instructions'],usage:{},agent_text:{},unmanaged_routes:false} : url==='/api/local-ai/models' ? {stt:{},tts:{},llm:[]} : {}}));
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Settings for '+name}));
    const dialog=await screen.findByRole('region', {name:/Edit Provider:/});
    expect(await within(dialog).findByText('providers.'+name+'.greeting')).toBeVisible();
    expect(within(dialog).queryByDisplayValue('unused greeting')).toBeNull();
    expect(within(dialog).queryByDisplayValue('unused prompt')).toBeNull();
    expect(within(dialog).getByRole('link',{name:'Manage agents'})).toHaveAttribute('href','/agents');
});

it.each([
    ['no default agent',{deprecations:[],usage:{},agent_text:{},unmanaged_routes:true}],
    ['missing ownership data',{}],
    ['malformed agent links',{deprecations:[],usage:{'providers.fixture.greeting':[null]},agent_text:{},unmanaged_routes:false}],
])('keeps existing effective provider text editable for %s',async (_label,data)=>{
    mock.config.providers.fixture.greeting='Existing fallback';
    vi.mocked(axios.get).mockResolvedValue({data});
    const dialog=await edit();
    expect(within(dialog).getByDisplayValue('Existing fallback')).toBeVisible();
    expect(within(dialog).queryByText(/no longer used/)).toBeNull();
    expect(within(dialog).queryByRole('link',{name:'Front desk agent'})).toBeNull();
});

it('opens the shared key editor directly from the Providers page',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Manage API keys'}));
    expect(await screen.findByRole('button',{name:'Add OpenAI API Key'})).toBeVisible();
});

it('also removes obsolete text from the generic custom field editor without hiding other custom values',async()=>{
    mock.config.providers={custom_llm:{type:'custom',capabilities:['llm'],enabled:true,greeting:'old modular greeting',vendor_option:'keep this option'}};
    vi.mocked(axios.get).mockResolvedValue({data:{deprecations:['providers.custom_llm.greeting'],usage:{},agent_text:{},unmanaged_routes:false}});
    render(<MemoryRouter initialEntries={['/providers?tab=modular']}><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Settings for custom_llm'}));
    const dialog=await screen.findByRole('region', {name:/Edit Provider:/});
    expect(await within(dialog).findByText('providers.custom_llm.greeting')).toBeVisible();
    expect(within(dialog).queryByDisplayValue('old modular greeting')).toBeNull();
    fireEvent.click(within(dialog).getByRole('tab',{name:'Advanced'}));
    expect(within(dialog).getByDisplayValue('keep this option')).toBeVisible();
});

it('omits a previously configured empty text key when its control is hidden',async()=>{
    mock.config.providers.fixture.instructions='';
    vi.mocked(axios.get).mockResolvedValue({data:{deprecations:[],usage:{},agent_text:{},unmanaged_routes:false}});
    const dialog=await edit();
    fireEvent.click(within(dialog).getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalled());
    const write=vi.mocked(axios.post).mock.calls[0][1] as {content:string;preserve_agent_text:boolean};
    expect(write.content).not.toContain('instructions:');expect(write.preserve_agent_text).toBe(true);
});

it('retains a dormant provider fallback with a disabled label and the actual inheritor',async()=>{
    mock.config.providers.fixture={...mock.config.providers.fixture,enabled:false,greeting:'When re-enabled'};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.includes('section=deprecations')?{
        deprecations:[],usage:{'providers.fixture.greeting':[{slug:'desk',display_name:'Front desk'}]},agent_text:{},unmanaged_routes:false,
    }:{}}));
    const dialog=await edit();
    expect(within(dialog).getByDisplayValue('When re-enabled')).toBeEnabled();
    expect(within(dialog).getByText(/provider is disabled/i)).toBeVisible();
    expect(within(dialog).getByRole('link',{name:'Front desk'})).toBeVisible();
    expect(within(dialog).queryByText(/no longer used/)).toBeNull();
});


it('shows exact reference validation save refusal and preserves the editable draft', async () => {
    const dialog = await edit();
    vi.mocked(axios.post).mockRejectedValueOnce({isAxiosError: true, response: referenceErrors.unknownProvider});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Unknown provider'));
    expect(screen.getByDisplayValue('Front desk')).toBeTruthy();
    expect(within(dialog).getByRole('button', {name: 'Save Changes'}).hasAttribute('disabled')).toBe(false);
});

it('keeps the provider and shows agents when the server refuses a raced deletion', async () => {
    render(<MemoryRouter><Page/></MemoryRouter>);
    vi.mocked(axios.post).mockRejectedValueOnce({response: referenceErrors.providerDelete});
    fireEvent.click(await screen.findByRole('button', {name: 'Delete provider fixture'}));
    const error = await screen.findByRole('dialog', {name: 'Cannot delete provider'});
    expect(within(error).getByRole('alert').textContent).toBe('In use by agents: Front Desk');
    expect(screen.getByRole('button', {name: 'Settings for fixture'})).toBeTruthy();
});

it('keeps the saved provider route clean with the real navigation guard mounted', async () => {
    const router = createMemoryRouter([{path: '*', element: <><SettingsNavigationGuard/><Page/></>}], {initialEntries: ['/providers/fixture']});
    render(<RouterProvider router={router}/>);
    const dialog = await screen.findByRole('region', {name: /Edit Provider:/});
    fireEvent.change(within(dialog).getByPlaceholderText('Acme OpenAI Realtime'), {target: {value: 'Front desk'}});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(within(dialog).getByRole('button', {name: 'Save Changes'}).hasAttribute('disabled')).toBe(true));
    expect(router.state.location.pathname).toBe('/providers/fixture');
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull();
});
