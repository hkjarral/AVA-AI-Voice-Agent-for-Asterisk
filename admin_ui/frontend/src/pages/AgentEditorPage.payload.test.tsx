// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import AgentForm from '../components/agents/AgentForm';
import payloads from './__payloads__/AgentEditorPage.json';
vi.mock('axios');
vi.mock('sonner',()=>({toast:{error:vi.fn(),success:vi.fn(),custom:vi.fn()}}));
beforeEach(()=>{
    vi.clearAllMocks();
    vi.mocked(axios.get).mockImplementation(async path=>({data:String(path).endsWith('/yaml')?{content:'providers:\n  managed:\n    type: elevenlabs_agent\n    enabled: true\n'}:{tools:[],providers:[]}}));
    vi.mocked(axios.post).mockResolvedValue({data:{slug:'front_desk'}});
    vi.mocked(axios.patch).mockResolvedValue({data:{slug:'sales'}});
});
it('preserves the create request and generated slug, leaving untouched text inheriting',async()=>{
    render(<MemoryRouter><AgentForm isOpen onSaved={vi.fn()} onClose={vi.fn()} /></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText('Display Name'),{target:{value:'Front desk'}});
    const provider=await screen.findByRole('option',{name:/\[Provider\] managed/});
    fireEvent.change(provider.parentElement!,{target:{value:'provider:managed'}});
    fireEvent.click(screen.getByRole('button',{name:'Create agent'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith(payloads.create.endpoint,{...payloads.create.body,greeting:'',prompt:''}));
});
it('keeps untouched settings out of an appearance-only PATCH',async()=>{
    render(<MemoryRouter><AgentForm isOpen onSaved={vi.fn()} onClose={vi.fn()} agent={{slug:'sales',display_name:'Sales',provider:'managed',prompt:'Keep',is_active:1,is_default:1,is_operator_managed:0}}/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Female'}));fireEvent.click(screen.getByRole('button',{name:/save changes/i}));
    await waitFor(()=>expect(axios.patch).toHaveBeenCalledWith(payloads.patch.endpoint,payloads.patch.body));
});

it('makes one visible route greeting an ordinary agent edit while preserving prompt inheritance',async()=>{
    const report={deprecations:[],usage:{},unmanaged_routes:false,agent_text:{sales:{greeting:{owned:false,routes:[
        {name:'desk',kind:'pipeline',source:'llm_defaults',key:'llm.initial_greeting',value:'Front desk route greeting'},
        {name:'night',kind:'provider',source:'provider:night',key:'providers.night.greeting',environment_managed:true,value:null},
        {name:'private',kind:'provider',source:'provider:private',value_hidden:true,value:'must-stay-private'},
        {name:'undetermined',kind:'provider',source:'unknown',value:'unverified-value'},
    ]},prompt:{owned:false,routes:[{name:'night',kind:'provider',source:'builtin',value:null}]}}}};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.includes('section=deprecations')?report:url.endsWith('/yaml')?{content:'providers: {managed: {type: elevenlabs_agent}}'}:{tools:[],providers:[]}}));
    render(<MemoryRouter><AgentForm isOpen initialSection="conversation" onSaved={vi.fn()} onClose={vi.fn()} agent={{slug:'sales',display_name:'Sales',provider:'managed',prompt:'',is_active:1,is_default:0,is_operator_managed:0}}/></MemoryRouter>);
    expect(await screen.findByText('Front desk route greeting')).toBeVisible();
    expect(within(screen.getByRole('region',{name:'Inherited greeting by route'})).getByText(/selecting Save Changes uses it for every route/)).toBeVisible();
    expect(screen.getByText('Managed by environment')).toBeVisible();
    expect(screen.getByText('Value hidden')).toBeVisible();
    expect(screen.getByText('Value unavailable')).toBeVisible();
    expect(screen.queryByText('must-stay-private')).toBeNull();
    expect(screen.queryByText('unverified-value')).toBeNull();
    expect(screen.queryByRole('button',{name:'Make this the agent’s prompt'})).toBeNull();
    expect(screen.getAllByRole('button',{name:'Make this the agent’s greeting'})).toHaveLength(1);
    fireEvent.click(screen.getByRole('button',{name:'Make this the agent’s greeting'}));
    expect(axios.patch).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales',{greeting:'Front desk route greeting'}));
});

it('edits inherited caller inactivity in the agent override without replacing other overrides',async()=>{
    render(<MemoryRouter><AgentForm isOpen initialSection="advanced" onSaved={vi.fn()} onClose={vi.fn()} agent={{
        slug:'sales',display_name:'Sales',provider:'managed',prompt:'Keep',is_active:1,is_default:0,is_operator_managed:0,
        extra_json:JSON.stringify({other_setting:'retain',no_input:{grace_timeout_sec:11}}),
    }}/></MemoryRouter>);
    const input=await screen.findByLabelText('Initial Silence (sec)');
    fireEvent.change(input,{target:{value:'37'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.patch).toHaveBeenCalled());
    const [endpoint,body]=vi.mocked(axios.patch).mock.calls[0] as [string,{extra_json:string}];
    expect(endpoint).toBe('/api/agents/sales');
    expect(JSON.parse(body.extra_json)).toMatchObject({other_setting:'retain',no_input:{initial_timeout_sec:37,grace_timeout_sec:11}});
});

it('starts a new agent with inherited text and includes built-in intent only after choosing it',async()=>{
    render(<MemoryRouter><AgentForm isOpen onSaved={vi.fn()} onClose={vi.fn()}/></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText('Display Name'),{target:{value:'Unmarked agent'}});
    const provider=await screen.findByRole('option',{name:/\[Provider\] managed/});
    fireEvent.change(provider.parentElement!,{target:{value:'provider:managed'}});
    fireEvent.click(screen.getByRole('tab',{name:'Conversation'}));
    expect(screen.getByLabelText('Greeting')).toHaveValue('');
    expect(screen.getByLabelText('Prompt')).toHaveValue('');
    fireEvent.click(screen.getByLabelText('Use the built-in greeting'));
    fireEvent.click(screen.getByRole('button',{name:'Create agent'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/agents',expect.objectContaining({
        greeting:'',prompt:'',text_modes:{greeting:'builtin'},
    })));
});
