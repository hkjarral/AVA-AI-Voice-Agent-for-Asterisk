// @vitest-environment jsdom
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {createMemoryRouter, MemoryRouter, RouterProvider} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {QueryContext, QueryStore} from '../lib/query';
import Page from './PipelinesPage';
import SettingsNavigationGuard from '../components/SettingsNavigationGuard';
import golden from './__payloads__/PipelinesPage.json';
import referenceErrors from './__payloads__/referenceErrors.json';
const mock=vi.hoisted(()=>({config:{} as Record<string,any>,read:vi.fn(), confirm:vi.fn()}));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:mock.confirm})}));
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config}),loadConfigYaml:mock.read}));
import {TextInput} from '../components/ui/TextInput';
vi.mock('../components/config/PipelineForm',()=>({default:({config,onChange}:{config:Record<string,string>;onChange:(value:Record<string,string>)=>void})=><TextInput aria-label="Draft" value={config.description||''} onChange={e=>onChange({...config,description:e.target.value})}/>}));
beforeEach(()=>{
    vi.clearAllMocks();mock.confirm.mockResolvedValue(true);mock.read.mockImplementation(async()=>({config:mock.config,yamlError:null}));mock.config={providers:{local_stt:{capabilities:['stt']},local_llm:{capabilities:['llm']},local_tts:{capabilities:['tts']}},pipelines:{fixture:{stt:'local_stt',llm:'local_llm',tts:'local_tts',tools:['old']}}};
    vi.mocked(axios.get).mockResolvedValue({data:{}});vi.mocked(axios.post).mockResolvedValue({data:{}});
});
async function edit() {
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Edit pipeline fixture'}));
    const dialog=await screen.findByTestId('pipeline-settings');
    fireEvent.change(within(dialog).getByLabelText('Draft'),{target:{value:'Front desk'}});
    return dialog;
}
it('preserves the original edit endpoint and YAML request body',async()=>{
    const dialog=await edit();
    fireEvent.click(within(dialog).getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalled());
    expect(axios.post).toHaveBeenCalledWith(golden.endpoint,golden.body);
});

it('keeps the draft and declines a stale whole-document write',async()=>{
    const dialog=await edit();
    mock.config={...mock.config,operator_note:'concurrent update'};
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(within(dialog).getByRole('alert').textContent).toMatch(/configuration changed/i));
    expect(axios.post).not.toHaveBeenCalled();
    expect(screen.getByDisplayValue('Front desk')).toBeTruthy();
});

it('retains an independent create action and a labelled dialog',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'+ Add pipeline'}));
    const dialog=await screen.findByTestId('pipeline-settings');
    expect(within(dialog).getByRole('button',{name:'Create pipeline'})).toBeTruthy();
    expect(within(dialog).queryByRole('button',{name:'Save Changes'})).toBeNull();
});

it('renders cached records immediately and retains them if a background refresh fails',async()=>{
    const store=new QueryStore();
    const view=<QueryContext.Provider value={store}><MemoryRouter><Page/></MemoryRouter></QueryContext.Provider>;
    const label='Edit pipeline fixture';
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
it('captures the original activation request body',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    const select=await screen.findByRole('combobox');
    fireEvent.change(select,{target:{value:'fixture'}});
    await act(async()=>{});
    expect(axios.post).not.toHaveBeenCalled();
    // From M3 onward selection is staged; submit the same activation through the common keyboard gesture.
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(axios.post).toHaveBeenCalled());
    expect(axios.post).toHaveBeenCalledWith(golden.activation.endpoint,golden.activation.body);
});

it('declines stale activation and keeps the selected pipeline for review',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    const select=await screen.findByRole('combobox');
    fireEvent.change(select,{target:{value:'fixture'}});
    mock.config={...mock.config,operator_note:'Updated elsewhere'};
    fireEvent.keyDown(window,{key:'s',metaKey:true});
    expect((await screen.findByRole('alert')).textContent).toMatch(/configuration changed/i);
    expect((select as HTMLSelectElement).value).toBe('fixture');
    expect(axios.post).not.toHaveBeenCalled();
});
it('asks before discarding the staged active pipeline when opening a resource editor',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    const select=await screen.findByRole('combobox');
    fireEvent.change(select,{target:{value:'fixture'}});
    mock.confirm.mockResolvedValueOnce(false);
    const edit=screen.getByRole('button',{name:'Edit pipeline fixture'});
    fireEvent.click(edit);
    await waitFor(()=>expect(mock.confirm).toHaveBeenCalled());
    expect(screen.queryByTestId('pipeline-settings')).toBeNull();
    expect((select as HTMLSelectElement).value).toBe('fixture');
    fireEvent.click(edit);
    expect(await screen.findByTestId('pipeline-settings')).toBeTruthy();
    expect(screen.getAllByRole('button',{name:'Save Changes'})).toHaveLength(1);
    expect(axios.post).not.toHaveBeenCalled();
});

it('saves the live pipeline prompt alongside its existing options and identifies the inheriting agent',async()=>{
    mock.config.pipelines.fixture.options={llm:{system_prompt:'Legacy pipeline instruction',temperature:0.4}};
    vi.mocked(axios.get).mockResolvedValue({data:{deprecations:[],usage:{'pipelines.fixture.options.llm.system_prompt':[{slug:'desk',display_name:'Front desk'}]},agent_text:{},unmanaged_routes:false}});
    const dialog=await edit();
    const input=await within(dialog).findByLabelText('System Prompt');
    expect(within(dialog).getByRole('link',{name:'Front desk'}).getAttribute('href')).toBe('/agents/desk/edit?section=conversation');
    fireEvent.change(input,{target:{value:'Edited pipeline fallback'}});
    fireEvent.click(within(dialog).getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalled());
    const body=vi.mocked(axios.post).mock.calls[0][1] as {content:string};
    expect(body.content).toContain('system_prompt: Edited pipeline fallback');expect(body.content).toContain('temperature: 0.4');
});

it('blocks deletion when agent usage is unavailable',async()=>{
    vi.mocked(axios.get).mockRejectedValue(new Error('offline'));
    render(<MemoryRouter><Page/></MemoryRouter>);
    const button=await screen.findByRole('button',{name:'Delete pipeline fixture'});
    await waitFor(()=>expect(button.hasAttribute('disabled')).toBe(true));
    fireEvent.click(button);
    expect(mock.confirm).not.toHaveBeenCalled();
    expect(axios.post).not.toHaveBeenCalled();
});
it('blocks deletion for pipeline users from the agent store',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:String(url)==='/api/agents'?[{slug:'desk',display_name:'Front desk',extra_json:JSON.stringify({pipeline:'fixture'})}]:{}}));
    render(<MemoryRouter><Page/></MemoryRouter>);
    await screen.findByRole('link',{name:'Front desk'});
    expect(screen.getByRole('button',{name:'Delete pipeline fixture'}).hasAttribute('disabled')).toBe(true);
});

it('reports the worst component health without testing providers',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:String(url)==='/api/agents'?[]:String(url)==='/api/providers/health'?{providers:{local_stt:{status:'healthy'},local_llm:{status:'error'},local_tts:{status:'degraded'}}}:{}}));
    render(<MemoryRouter><Page/></MemoryRouter>);
    expect(await screen.findByText('LLM failing')).toBeTruthy();
    expect(screen.getByRole('link',{name:'Open local_llm in Providers →'})).toBeTruthy();
    expect(axios.post).not.toHaveBeenCalled();
});
it('asks before leaving a dirty pipeline settings page',async()=>{
    await edit();
    mock.confirm.mockResolvedValueOnce(false);
    fireEvent.click(screen.getByRole('link',{name:'Back to pipelines'}));
    await waitFor(()=>expect(mock.confirm).toHaveBeenCalled());
    expect(screen.getByDisplayValue('Front desk')).toBeTruthy();
    mock.confirm.mockResolvedValueOnce(true);
    fireEvent.click(screen.getByRole('link',{name:'Back to pipelines'}));
    await waitFor(()=>expect(screen.queryByTestId('pipeline-settings')).toBeNull());
});


it('shows exact reference validation save refusal and preserves the editable draft', async () => {
    const dialog = await edit();
    vi.mocked(axios.post).mockRejectedValueOnce({isAxiosError: true, response: referenceErrors.unknownProvider});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(within(dialog).getByRole('alert').textContent).toBe('Unknown provider'));
    expect(screen.getByDisplayValue('Front desk')).toBeTruthy();
    expect(within(dialog).getByRole('button', {name: 'Save Changes'}).hasAttribute('disabled')).toBe(false);
});

it('keeps the pipeline and shows agents when the server refuses a raced deletion', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({data: url === '/api/agents' ? [] : {}}));
    render(<MemoryRouter><Page/></MemoryRouter>);
    vi.mocked(axios.post).mockRejectedValueOnce({response: referenceErrors.pipelineDelete});
    const button = await screen.findByRole('button', {name: 'Delete pipeline fixture'});
    await waitFor(() => expect(button.hasAttribute('disabled')).toBe(false));
    fireEvent.click(button);
    const error = await screen.findByRole('dialog', {name: 'Cannot delete pipeline'});
    expect(within(error).getByRole('alert').textContent).toBe('In use by agents: Front Desk');
    expect(screen.getByRole('button', {name: 'Edit pipeline fixture'})).toBeTruthy();
});

it('returns to the directory after a successful save with the real navigation guard mounted', async () => {
    const router = createMemoryRouter([{path: '/pipelines/:name?', element: <><SettingsNavigationGuard/><Page/></>}], {initialEntries: ['/pipelines/fixture']});
    render(<RouterProvider router={router}/>);
    const dialog = await screen.findByTestId('pipeline-settings');
    fireEvent.change(within(dialog).getByLabelText('Draft'), {target: {value: 'Front desk'}});
    fireEvent.click(within(dialog).getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(router.state.location.pathname).toBe('/pipelines'));
    expect(screen.queryByTestId('pipeline-settings')).toBeNull();
    expect(mock.confirm).not.toHaveBeenCalled();
});


it('labels the existing edit action as a text button while keeping its tooltip and read-only open',async()=>{
    render(<MemoryRouter><Page/></MemoryRouter>);
    const edit=await screen.findByRole('button',{name:'Edit pipeline fixture'});
    expect(edit.textContent?.trim()).toBe('Edit');
    expect(edit.title).toBe('Edit pipeline fixture');
    expect(screen.queryByRole('button',{name:/^Test/})).toBeNull();
    fireEvent.click(edit);
    expect(await screen.findByTestId('pipeline-settings')).toBeTruthy();
    expect(axios.post).not.toHaveBeenCalled();
});

it('shows Edited N ago only when the server returns an edit time',async()=>{
    const now=Date.now();
    mock.config={...mock.config,pipelines:{...mock.config.pipelines,second:{stt:'local_stt',llm:'local_llm',tts:'local_tts'}}};
    vi.mocked(axios.get).mockImplementation(async url=>({data:String(url)==='/api/config/pipelines'?{pipelines:[{name:'fixture',updated_at:new Date(now-3*86_400_000).toISOString()},{name:'second',updated_at:null}]}:{}}));
    render(<MemoryRouter><Page/></MemoryRouter>);
    expect(await screen.findByText('Edited 3 d ago')).toBeTruthy();
    expect(screen.getAllByText(/^Edited /)).toHaveLength(1);
});
it('filters pipeline cards by name or component and keeps menu actions as text',async()=>{
    mock.config={...mock.config,pipelines:{...mock.config.pipelines,cloud:{stt:'cloud_stt',llm:'local_llm',tts:'local_tts'}}};
    render(<MemoryRouter><Page/></MemoryRouter>);
    const search=await screen.findByRole('searchbox',{name:'Search pipelines'});
    fireEvent.change(search,{target:{value:'cloud_stt'}});
    expect(screen.queryByRole('button',{name:'Edit pipeline fixture'})).toBeNull();
    expect(screen.getByRole('button',{name:'Edit pipeline cloud'})).toBeTruthy();
    expect(screen.getByRole('button',{name:'Clone pipeline cloud'}).textContent).toBe('Clone');
    expect(screen.getByRole('button',{name:'Delete pipeline cloud'}).textContent).toBe('Delete');
    expect(screen.queryAllByRole('button',{name:/help/i})).toHaveLength(0);
});
