// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {beforeEach,expect,it,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import axios from 'axios';
import TestAgentModal from './TestAgentModal';

vi.mock('axios');
const subject={slug:'desk',display_name:'Front desk'};
const response=(reply='', greeting:string|null='Hello from the desk')=>({
    greeting,reply,would_call:[],trace:[{step:'resolve',ms:4,detail:'Selected agent'},{step:'model',ms:12,detail:'Fixture adapter'}],
    engine:{provider:'local',model:'fixture-text',mode:'native_text'},notes:[],total_ms:17,
});
const routes=[{name:'night',kind:'provider',value:'Night greeting',source:'provider:night',key:'providers.night.greeting'},
    {name:'support',kind:'pipeline',value:null,source:'builtin',key:null}];
function view(selected=subject) {
    return <MemoryRouter><TestAgentModal subject={selected} onClose={vi.fn()}/></MemoryRouter>;
}
beforeEach(()=>{
    vi.resetAllMocks();
    vi.mocked(axios.get).mockResolvedValue({data:{deprecations:[],usage:{},unmanaged_routes:false,agent_text:{desk:{greeting:{owned:false,routes},prompt:{owned:true,routes:[]}}}}});
    vi.mocked(axios.post).mockResolvedValue({data:response()});
});

it('opens with just the resolved greeting, sends real typed history, and presents trace and tool intent without tool actions',async()=>{
    render(view());
    expect(await screen.findByText('Hello from the desk')).toBeVisible();
    expect(screen.getByText('Typed test · no phone call · tools are not run')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/agents/desk/test/turn',{route:null,messages:[]},expect.objectContaining({signal:expect.any(AbortSignal)}));
    vi.mocked(axios.post).mockResolvedValueOnce({data:{...response('I can help.',null),would_call:[{tool:'transfer',arguments:{phone:'private-fixture'}}]}});
    fireEvent.change(screen.getByLabelText('Your message'),{target:{value:'Please transfer me.'}});
    fireEvent.click(screen.getByRole('button',{name:'Send'}));
    expect(await screen.findByText('I can help.')).toBeVisible();
    expect(screen.getByLabelText('Your message')).toHaveFocus();
    expect(screen.getByText('Would call: transfer')).toBeVisible();
    expect(screen.queryByText('private-fixture')).toBeNull();
    const trace=screen.getByRole('region',{name:'Turn trace'});
    expect(within(trace).getByText('4 ms')).toBeVisible();
    expect(within(trace).getByText('12 ms')).toBeVisible();
    expect(within(trace).getByText('17 ms')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Your message'),{target:{value:'  Thanks  '}});
    fireEvent.submit(screen.getByRole('form',{name:'Send a test message'}));
    await waitFor(()=>expect(axios.post).toHaveBeenLastCalledWith('/api/agents/desk/test/turn',{route:null,messages:[
        {role:'user',content:'Please transfer me.'},{role:'assistant',content:'I can help.'},{role:'user',content:'Thanks'},
    ]},expect.anything()));
    expect(vi.mocked(axios.post).mock.calls.every(([url])=>url.endsWith('/test/turn'))).toBe(true);
});

it('aborts old replies on route or agent changes and starts from a fresh greeting after closing',async()=>{
    const page=render(view());
    await screen.findByText('Hello from the desk');
    let late:(value:unknown)=>void=()=>{};
    vi.mocked(axios.post).mockImplementationOnce(()=>new Promise(resolve=>{late=resolve;}));
    fireEvent.change(screen.getByLabelText('Your message'),{target:{value:'old turn'}});
    fireEvent.click(screen.getByRole('button',{name:'Send'}));
    const requests=vi.mocked(axios.post).mock.calls;
    const signal=requests[requests.length-1][2]?.signal;
    vi.mocked(axios.post).mockResolvedValueOnce({data:response('','Night greeting')});
    fireEvent.change(await screen.findByLabelText('Test route'),{target:{value:'provider:night'}});
    await screen.findByText('Night greeting');expect(signal?.aborted).toBe(true);
    await act(async()=>late({data:response('wrong agent',null)}));
    expect(screen.queryByText('wrong agent')).toBeNull();
    expect(axios.post).toHaveBeenLastCalledWith('/api/agents/desk/test/turn',{route:{selector:'provider',value:'night'},messages:[]},expect.anything());
    page.rerender(view({slug:'sales',display_name:'Sales'}));await screen.findByText('Hello from the desk');
    expect(screen.queryByText('Night greeting')).toBeNull();expect(screen.queryByLabelText('Test route')).toBeNull();
    page.unmount();render(view());await screen.findByText('Hello from the desk');
    expect(axios.post).toHaveBeenLastCalledWith('/api/agents/desk/test/turn',{route:null,messages:[]},expect.anything());
});

it('shows the typed 503 reason and provider settings link, then identifies a stand-in after retry',async()=>{
    vi.mocked(axios.post).mockRejectedValueOnce({response:{status:503,data:{detail:{error:'no_text_path',reason:'No text provider is configured.'}}}});
    vi.mocked(axios.post).mockResolvedValueOnce({data:{...response(),engine:{provider:'fixture',model:'small',mode:'stand_in'},notes:['Timing and wording may differ on a real call.']}});
    render(view());
    expect(await screen.findByRole('alert')).toHaveTextContent('No text provider is configured.');
    expect(screen.getByRole('link',{name:'Provider settings'})).toHaveAttribute('href','/providers');
    fireEvent.click(screen.getByRole('button',{name:'Retry'}));
    expect(await screen.findByText(/stand-in model/i)).toBeVisible();
    expect(screen.getByText('Timing and wording may differ on a real call.')).toBeVisible();
});
it('tests a draft through the unsaved endpoint without creating an agent',async()=>{
    const draft={display_name:'Draft desk',engine:'local',prompt:'Synthetic role'};
    render(<MemoryRouter><TestAgentModal subject={{draft}} onClose={vi.fn()}/></MemoryRouter>);
    await screen.findByText('Hello from the desk');
    expect(axios.post).toHaveBeenCalledWith('/api/agents/test/turn',{agent:{draft},route:null,messages:[]},expect.anything());
    expect(axios.post).toHaveBeenCalledTimes(1);
});

it('only offers enabled route overrides, even when inheritance also reports a dormant provider',async()=>{
    const dormant={name:'retired',kind:'provider',value:'Former greeting',provider_disabled:true};
    vi.mocked(axios.get).mockResolvedValue({data:{deprecations:[],usage:{},unmanaged_routes:false,agent_text:{desk:{greeting:{owned:false,routes:[...routes,dormant]},prompt:{owned:true,routes:[]}}}}});
    render(view());
    expect(await screen.findByRole('option',{name:'Provider · night'})).toBeVisible();
    expect(screen.queryByRole('option',{name:'Provider · retired'})).toBeNull();
});

it('explains the split-host limitation without rendering a remote error body',async()=>{
    vi.mocked(axios.post).mockRejectedValue({response:{status:503,data:{error:'loopback_required',reason:'untrusted remote detail'}}});
    render(view());
    expect(await screen.findByText(/same host.*loopback/i)).toBeVisible();
    expect(screen.queryByText('untrusted remote detail')).toBeNull();
});
