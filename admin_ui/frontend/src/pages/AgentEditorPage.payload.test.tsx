// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import AgentForm from '../components/agents/AgentForm';
import payloads from './__payloads__/AgentEditorPage.json';
vi.mock('axios');
vi.mock('sonner',()=>({toast:{error:vi.fn(),success:vi.fn()}}));
beforeEach(()=>{
    vi.mocked(axios.get).mockImplementation(async path=>({data:String(path).endsWith('/yaml')?{content:'providers:\n  managed:\n    type: elevenlabs_agent\n    enabled: true\n'}:{tools:[],providers:[]}}));
    vi.mocked(axios.post).mockResolvedValue({data:{slug:'front_desk'}});
    vi.mocked(axios.patch).mockResolvedValue({data:{slug:'sales'}});
});
it('preserves the full create request including defaults and the generated slug',async()=>{
    render(<MemoryRouter><AgentForm isOpen onSaved={vi.fn()} onClose={vi.fn()} /></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText('Display Name'),{target:{value:'Front desk'}});
    const provider=await screen.findByRole('option',{name:/\[Provider\] managed/});
    fireEvent.change(provider.parentElement!,{target:{value:'provider:managed'}});
    fireEvent.click(screen.getByRole('button',{name:/create agent|save changes/i}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith(payloads.create.endpoint,payloads.create.body));
});
it('keeps untouched settings out of an appearance-only PATCH',async()=>{
    render(<MemoryRouter><AgentForm isOpen onSaved={vi.fn()} onClose={vi.fn()} agent={{slug:'sales',display_name:'Sales',provider:'managed',prompt:'Keep',is_active:1,is_default:1,is_operator_managed:0}}/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Female'}));fireEvent.click(screen.getByRole('button',{name:/save changes/i}));
    await waitFor(()=>expect(axios.patch).toHaveBeenCalledWith(payloads.patch.endpoint,payloads.patch.body));
});
