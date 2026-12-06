// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import axios from 'axios';
import {afterEach,expect,it,vi} from 'vitest';
import ChatEngineBackups from './ChatEngineBackups';
vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
const data={default:'backup',overrides:{desk:'second'},version:3,engines:['backup','second'],agents:['desk'],switch_revisions:[42]};
it('saves global and per-agent presets with their version and shows usable switch back wording',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data});
    vi.mocked(axios.put).mockResolvedValue({data:{...data,version:4,overrides:{}}});
    render(<ChatEngineBackups/>);
    expect(await screen.findByLabelText('Default backup engine')).toHaveValue('backup');
    expect(screen.getByLabelText('Backup engine for desk')).toHaveValue('second');
    expect(screen.getByText(/Switch back engine change revision 42/)).toBeVisible();
    fireEvent.change(screen.getByLabelText('Backup engine for desk'),{target:{value:''}});
    fireEvent.click(screen.getByRole('button',{name:'Save backup engines'}));
    expect(await screen.findByText('Backup engines saved.')).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/actions/backups',{default:'backup',overrides:{},expected:3});
});
it('requires refresh after an uncertain settings save',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data});
    vi.mocked(axios.put).mockRejectedValue(new Error('conflict'));
    render(<ChatEngineBackups/>);
    fireEvent.click(await screen.findByRole('button',{name:'Save backup engines'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/refresh/i);
});
it('offers optional checks while explaining that a chat request performs its own check',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data});
    vi.mocked(axios.post).mockResolvedValue({data:{serviceable:true,message:'Session check passed; expires in five minutes.'}});
    render(<ChatEngineBackups/>);
    const check=await screen.findByRole('button',{name:'Check engine backup'});
    expect(screen.getByText('AVA checks each backup itself when you ask to switch.')).toBeVisible();
    fireEvent.focus(screen.getByRole('button',{name:'Help for Default backup engine'}));
    expect(await screen.findByRole('tooltip')).toHaveTextContent(/You do not need to run a check here first.*key or account check does not prove/);
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(check);
    expect(await screen.findByText('Session check passed; expires in five minutes.')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/chat/actions/engine-check/backup');
});

it('puts each help trigger in its label row and gives every backup select the same width',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...data,agents:['desk','sales']}});
    render(<ChatEngineBackups/>);
    await screen.findByLabelText('Default backup engine');
    for(const name of ['Default backup engine','Backup engine for desk','Backup engine for sales']){
        const trigger=screen.getByRole('button',{name:'Help for '+name});
        expect(screen.getByText(name,{selector:'label'}).parentElement).toContainElement(trigger);
        expect(screen.getByLabelText(name)).toHaveClass('w-full','max-w-sm');
    }
    const intro=screen.getByRole('region',{name:'Backup engines'}).querySelectorAll(':scope > p');
    expect(Array.from(intro).slice(0,2).map(p=>p.textContent!.length).every(length=>length<=110)).toBe(true);
});
