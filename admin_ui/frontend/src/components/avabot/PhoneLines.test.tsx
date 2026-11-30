// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import axios from 'axios';
import PhoneLines from './PhoneLines';
vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
const id = 'a'.repeat(24);
const row = {id, name:'Customer line',default_name:'Customer line',custom_name:false,status:'registered'};
const snapshot = {version:2,coverage:'known',lines:[row],observed_at:100,reason:null,limitations:''};
function show(canName=true){render(<MemoryRouter><PhoneLines canName={canName}/></MemoryRouter>);}
it('saves a name against the exact registration and resets it to the default',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockResolvedValueOnce({data:{...snapshot,version:3,lines:[{...row,name:'Front desk',custom_name:true}]}})
        .mockResolvedValueOnce({data:{...snapshot,version:4}});
    show();
    const input=await screen.findByRole('textbox',{name:'Name this line — Customer line'});
    fireEvent.change(input,{target:{value:'Front desk'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('textbox',{name:'Name this line — Front desk'})).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/phone-lines/'+id+'/name',{expected:2,name:'Front desk'});
    fireEvent.click(screen.getByRole('button',{name:/Use default name/}));
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.put).toHaveBeenLastCalledWith('/api/chat/phone-lines/'+id+'/name',{expected:3,name:null}));
});
it('withholds editing on unknown coverage or when the operator has read access alone',async()=>{
    vi.mocked(axios.get).mockResolvedValueOnce({data:{...snapshot,coverage:'unknown',lines:[],reason:'Check local line access.'}})
        .mockResolvedValueOnce({data:snapshot});
    show(false);
    expect(await screen.findByText('Check local line access.')).toBeVisible();
    expect(screen.queryByRole('textbox')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Refresh trunks'}));
    expect((await screen.findAllByText('Customer line')).length).toBe(2);
    expect(screen.queryByRole('textbox')).toBeNull();
});
it('requires a fresh inventory after an uncertain save',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockRejectedValue({response:{status:409}});
    show();
    fireEvent.change(await screen.findByRole('textbox'),{target:{value:'Dispatch'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/refresh trunks/i);
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
});
it('describes registration separately from incoming call reachability',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    show(false);
    expect(await screen.findByText(/registered with the provider/i)).toBeVisible();
    expect(screen.getByText(/make a test call to check incoming calls/i)).toBeVisible();
});

it('lists trunks in a Trunk · Name · State · Alerts table with the trunk-check switch under the heading',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,lines:[row,{...row,id:'b'.repeat(24),name:'Backup',default_name:'trunk-backup',status:'unregistered'}]}});
    render(<MemoryRouter><PhoneLines canName={false} toggle={<p>Trunk check switch</p>} alertsOn/></MemoryRouter>);
    expect(await screen.findByRole('heading',{name:'Trunks'})).toBeVisible();
    expect(screen.getByText('Trunk check switch')).toBeVisible();
    expect(screen.getAllByRole('columnheader').map(cell=>cell.textContent)).toEqual(['Trunk','Name','State','Alerts']);
    expect(screen.getAllByRole('row')).toHaveLength(3);
    expect(screen.getByText('trunk-backup')).toBeVisible();
    expect(screen.getAllByText('Trunk down on')).toHaveLength(2);
    expect(screen.queryByText(/phone line/i)).toBeNull();
});
