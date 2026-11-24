// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {QueryContext, QueryStore} from '../lib/query';
import Page from './PipelinesPage';
import golden from './__payloads__/PipelinesPage.json';
const mock=vi.hoisted(()=>({config:{} as Record<string,any>,read:vi.fn()}));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:async()=>true})}));
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config}),loadConfigYaml:mock.read}));
import {TextInput} from '../components/ui/TextInput';
vi.mock('../components/config/PipelineForm',()=>({default:({config,onChange}:{config:Record<string,string>;onChange:(value:Record<string,string>)=>void})=><TextInput aria-label="Draft" value={config.description||''} onChange={e=>onChange({...config,description:e.target.value})}/>}));
beforeEach(()=>{
    vi.clearAllMocks();mock.read.mockImplementation(async()=>({config:mock.config,yamlError:null}));mock.config={providers:{local_stt:{capabilities:['stt']},local_llm:{capabilities:['llm']},local_tts:{capabilities:['tts']}},pipelines:{fixture:{stt:'local_stt',llm:'local_llm',tts:'local_tts',tools:['old']}}};
    vi.mocked(axios.get).mockResolvedValue({data:{}});vi.mocked(axios.post).mockResolvedValue({data:{}});
});
async function edit() {
    render(<MemoryRouter><Page/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Edit pipeline fixture'}));
    const dialog=await screen.findByRole('dialog');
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
    fireEvent.click(await screen.findByRole('button',{name:'Add Pipeline'}));
    const dialog=await screen.findByRole('dialog',{name:'Add Pipeline'});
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
