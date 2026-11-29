// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {ExportAgentButton,ImportAgentModal} from './AgentFileActions';
import {clearActivity,getActivity} from '../ui/notify';

vi.mock('axios');
const etag='"'+'a'.repeat(64)+'"';
const documentData={format:'ava-agent',format_version:1,exported_from:'8',agent:{display_name:'Sales',engine:{kind:'provider',name:'local'},greeting:'private input body'}};
const preview={display_name:'Sales (imported)',slug:'sales-imported',engine:{kind:'provider',name:'local'},settings:{voice:null,greeting:null,prompt:null,tools:[],advanced:{}},missing_engine:true,missing_tools:['calendar'],is_active:false};
const input=()=>screen.getByLabelText('Agent file');
const file=(value:unknown,name='agent.json')=>new File([JSON.stringify(value)],name,{type:'application/json'});
const mount=(onImported=vi.fn())=>render(<MemoryRouter><ImportAgentModal onClose={vi.fn()} onImported={onImported}/></MemoryRouter>);
beforeEach(()=>{vi.resetAllMocks();clearActivity();});
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();});
it('inspects before confirmation, shows a safe inactive preview and reports the actual collision-resolved result',async()=>{
    const imported=vi.fn();vi.mocked(axios.post).mockResolvedValueOnce({data:preview,headers:{etag}}).mockResolvedValueOnce({data:{...preview,display_name:'Sales (imported 2)',slug:'sales-imported-2',revision:44}});
    mount(imported);
    fireEvent.change(input(),{target:{files:[file(documentData)]}});
    expect(await screen.findByText('Sales (imported)')).toBeVisible();
    expect(screen.getByText('sales-imported')).toBeVisible();
    expect(screen.getByText(/will be created switched off/i)).toBeVisible();
    expect(screen.getByText(/local.*not configured/i)).toBeVisible();
    expect(screen.getByText(/calendar/)).toBeVisible();
    expect(screen.queryByText('private input body')).toBeNull();
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(axios.post).toHaveBeenCalledWith('/api/agents/import/inspect',documentData,expect.anything());
    fireEvent.click(screen.getByRole('button',{name:'Import agent'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/agents/import',documentData,{headers:{'If-Match':etag}}));
    expect(await within(screen.getByRole('dialog')).findByRole('link',{name:'Open Sales (imported 2)'})).toHaveAttribute('href','/agents/sales-imported-2/edit');
    expect(imported).toHaveBeenCalledTimes(1);
    // A long-running result: shown as a toast and kept in the bell's recent activity.
    expect(getActivity().entries[0]).toMatchObject({kind:'success',message:'Sales (imported 2) was created switched off.',href:'/agents/sales-imported-2/edit'});
});
it('rejects malformed and oversized selections locally and never reuses a stale preview',async()=>{
    let late:(value:unknown)=>void=()=>{};
    vi.mocked(axios.post).mockImplementationOnce(()=>new Promise(resolve=>{late=resolve;}));
    mount();fireEvent.change(input(),{target:{files:[file(documentData)]}});
    await waitFor(()=>expect(axios.post).toHaveBeenCalledTimes(1));
    fireEvent.change(input(),{target:{files:[new File(['x'.repeat(262145)],'large.json')]}});
    expect(await screen.findByRole('alert')).toHaveTextContent(/256 KB/i);
    await act(async()=>late({data:preview,headers:{etag}}));
    expect(screen.queryByRole('button',{name:'Import agent'})).toBeNull();
    fireEvent.change(input(),{target:{files:[new File(['invalid fixture contents'],'invalid.json')]}});
    expect(await screen.findByRole('alert')).toHaveTextContent(/valid JSON/i);
    expect(screen.queryByText('invalid fixture contents')).toBeNull();
    expect(axios.post).toHaveBeenCalledTimes(1);
});
it('displays a bounded refusal without reflecting arbitrary file text in an error',async()=>{
    vi.mocked(axios.post).mockRejectedValueOnce({response:{status:422,data:{detail:'fixture-secret-from-document'}}});
    mount();fireEvent.change(input(),{target:{files:[file(documentData)]}});
    expect(await screen.findByRole('alert')).toHaveTextContent(/valid agent file/i);
    expect(screen.queryByText(/fixture-secret-from-document/)).toBeNull();
    expect(screen.queryByRole('button',{name:'Import agent'})).toBeNull();
});
it('downloads the server-generated projection from the saved slug’s export endpoint and releases the object URL',async()=>{
    const create=vi.fn((_data:Blob)=> 'blob:fixture'),revoke=vi.fn();
    Object.defineProperty(URL,'createObjectURL',{configurable:true,value:create});
    Object.defineProperty(URL,'revokeObjectURL',{configurable:true,value:revoke});
    let filename='';vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(function(this:HTMLAnchorElement){filename=this.download;});
    vi.mocked(axios.get).mockResolvedValue({data:documentData,headers:{'content-disposition':'attachment; filename="../foreign.sh"'}});
    render(<ExportAgentButton slug="front desk" displayName="Front desk"/>);
    fireEvent.click(screen.getByRole('button',{name:'Export Front desk'}));
    await waitFor(()=>expect(create).toHaveBeenCalledTimes(1));
    expect(vi.mocked(axios.get).mock.calls[0][0]).toBe('/api/agents/front%20desk/export');
    expect(filename).toMatch(/^[\w-]+\.json$/);
    expect(create.mock.calls[0]).toHaveLength(1);expect(create.mock.calls[0][0]).toBeInstanceOf(Blob);
    await waitFor(()=>expect(revoke).toHaveBeenCalledWith('blob:fixture'));
});

it('shows the server-projected settings that will be saved before the import action',async()=>{
    const settings={voice:'alloy',greeting:null,prompt:'Welcome visitors',tools:[
        {name:'hangup_call',settings:{label:'Visitor hours'}}],advanced:{
        post_call_tools:['hangup_call'],tool_configs:{transfer:{destination_policy:'none'}},
        hangup_policy:{strategy:'extend',end_call:['good day']},email_enabled:false}};
    vi.mocked(axios.post).mockResolvedValueOnce({data:{...preview,settings},headers:{etag}});
    mount();fireEvent.change(input(),{target:{files:[file(documentData)]}});
    const region=await screen.findByRole('region',{name:'Import preview'});
    for(const text of ['alloy','Welcome visitors','hangup_call','Visitor hours','destination_policy','none','extend','good day','email_enabled','false']){
        expect(region).toHaveTextContent(text);
    }
    expect(region).not.toHaveTextContent('private input body');
    expect(axios.post).toHaveBeenCalledTimes(1);
});

it('shows the field and fixed private-data reason when an export refuses prose',async()=>{
    const detail='Cannot export prompt because it contains a credential or stored-value marker.';
    vi.mocked(axios.get).mockRejectedValueOnce({response:{status:422,data:{detail}}});
    const view=render(<div data-testid="header-row"><ExportAgentButton slug="desk" displayName="Desk"/></div>);
    fireEvent.click(screen.getByRole('button',{name:'Export Desk'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(detail);
    // The header row keeps its shape; the failure is a toast and a bell entry.
    expect(view.getByTestId('header-row').children).toHaveLength(1);
    expect(getActivity().entries[0]).toMatchObject({kind:'error',message:detail});
});

it('requires a fresh inspection when the server detects a changed import preview',async()=>{
    vi.mocked(axios.post)
        .mockResolvedValueOnce({data:preview,headers:{etag}})
        .mockRejectedValueOnce({response:{status:412,data:{detail:'private failure text'}}});
    mount();fireEvent.change(input(),{target:{files:[file(documentData)]}});
    fireEvent.click(await screen.findByRole('button',{name:'Import agent'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('The import preview changed.');
    expect(screen.queryByRole('button',{name:'Import agent'})).toBeNull();
    expect(screen.queryByText(/private failure text/)).toBeNull();
    expect(axios.post).toHaveBeenLastCalledWith('/api/agents/import',documentData,{headers:{'If-Match':etag}});
});
