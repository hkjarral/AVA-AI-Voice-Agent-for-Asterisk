// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import axios from 'axios';
import {MemoryRouter} from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import BusinessProfile from './BusinessProfile';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); });
const templates = {
    neutral: ['Hello, I’m {name}, your phone-system assistant.', 'Hello, I’m {name}, your phone-system assistant for {business}.'],
    friendly: ['Hi! I’m {name}, your phone-system assistant.', 'Hi! I’m {name}, your phone-system assistant for {business}.'],
    brief: ['{name} here.', '{name} here for {business}.'],
};
const profile = {bot_name:'',business_name:'',description:'',hours:'',time_zone:'',escalation_contact:'',escalation_method:'',tone:'',language:''};
it('previews the actual greeting and saves only after an explicit edit',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{profile,version:'first',templates}});
    const updated={...profile,bot_name:'Pip',business_name:'Elm Clinic',tone:'friendly'};
    vi.mocked(axios.put).mockResolvedValue({data:{profile:updated,version:'second',templates}});
    render(<MemoryRouter><BusinessProfile/></MemoryRouter>);
    expect(await screen.findByText('Hello, I’m AVA, your phone-system assistant.')).toBeVisible();
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
    expect(screen.getAllByRole('button',{name:/Help for/})).toHaveLength(9);
    fireEvent.change(screen.getByLabelText('Bot name'),{target:{value:'Pip'}});
    fireEvent.change(screen.getByLabelText('Business name'),{target:{value:'Elm Clinic'}});
    fireEvent.change(screen.getByLabelText('Tone'),{target:{value:'friendly'}});
    expect(screen.getByText('Hi! I’m Pip, your phone-system assistant for Elm Clinic.')).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByText(/^Saved( ·|$)/)).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/business-profile',{expected:'first',profile:updated});
});
it('keeps the draft when another administrator saves first and offers to load the latest',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{profile,version:'first',templates}});
    vi.mocked(axios.put).mockRejectedValue({response:{status:409}});
    render(<MemoryRouter><BusinessProfile/></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText('Bot name'),{target:{value:'Pip'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/has changed/);
    expect(screen.getByLabelText('Bot name')).toHaveValue('Pip');
    expect(screen.getByRole('button',{name:'Load saved profile'})).toBeVisible();
});
