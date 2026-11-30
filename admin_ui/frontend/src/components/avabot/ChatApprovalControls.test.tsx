// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {afterEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import AvaBotPage from '../../pages/AvaBotPage';
import ProposalCard from '../assistant/ProposalCard';
import {AttentionBanner} from '../../pages/home/AttentionBanner';

vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});

it('shows installation policy and privacy under Tools → Actions and changes it by version',async()=>{
    vi.mocked(axios.get).mockImplementation(async path=>({data:path.endsWith('approval-settings')?
        {enabled:true,version:4}:{generation:1,core_version:'test',channel_state:'disabled'}}));
    vi.mocked(axios.put).mockResolvedValue({data:{enabled:false,version:5}});
    render(<MemoryRouter initialEntries={['/ava-bot#operations']}><ConfirmDialogProvider><AvaBotPage named/></ConfirmDialogProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Configure Apply proposed changes'}));
    const button=await screen.findByRole('button',{name:'Turn off chat approval'});
    fireEvent.focus(screen.getByRole('button',{name:'About chat approval'}));
    expect(await screen.findByRole('tooltip')).toHaveTextContent(/anyone who takes over the bot service.*prompt and greeting wording/i);
    fireEvent.click(button);
    await screen.findByRole('button',{name:'Turn on chat approval'});
    expect(axios.put).toHaveBeenCalledWith('/api/chat/approval-settings',{enabled:false,expected:4});
});

it('requires an explicit owned destination and exact proposal before giving DM pickup instructions',async()=>{
    const ref={id:'a'.repeat(32),version:1,content_hash:'b'.repeat(64),summary:'Update greeting'};
    const proposal={...ref,target:'agent:desk',kind:'agent_update',state:'pending',changes:[{path:'greeting',before:'Hello',after:'Welcome'}],reasons:{greeting:'Welcome callers'}};
    const link={id:'d'.repeat(32),channel:'telegram',external_id:'fixture'};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path.endsWith('/links')?[link]:proposal}));
    vi.mocked(axios.post).mockResolvedValue({status:204});
    render(<MemoryRouter><ProposalCard reference={ref}/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Review in my direct chat'}));
    expect(axios.post).not.toHaveBeenCalled();
    const selector=await screen.findByRole('combobox',{name:'My linked chat'});
    fireEvent.change(selector,{target:{value:link.id}});
    fireEvent.click(screen.getByRole('button',{name:'Make available in my direct chat'}));
    await waitFor(()=>expect(screen.getByText(new RegExp('review proposal '+ref.id))).toBeVisible());
    expect(axios.post).toHaveBeenCalledWith('/api/chat/proposal-review',{
        link_id:link.id,id:ref.id,version:1,content_hash:ref.content_hash});
});

it('links to the exact Home revision and its Undo review',()=>{
    render(<MemoryRouter><AttentionBanner canUndo alert={{id:'chat-change-91',kind:'chat_change',subject:'Revision 91',
        summary:'Configuration changed from chat',detail:'An administrator applied revision 91 via Slack.',
        href:'/changes?rev=91',state:'open',last_seen:'today',severity:'warning'}}/></MemoryRouter>);
    expect(screen.getByRole('link',{name:/review revision and undo/i})).toHaveAttribute('href','/changes?rev=91');
});

it('exposes each revision and its details in the recent Home list below the priority item',async()=>{
    const {AlertsCard}=await import('../../pages/home/AlertsCard');
    const rows=[37,38].map(n=>({id:'chat-change-'+n,kind:'chat_change',subject:'Revision '+n,
        summary:'Configuration changed from chat',detail:'Fixture applied revision '+n+' via Slack.',
        href:'/changes?rev='+n,state:'open' as const,last_seen:'2026-11-25T00:00:00Z',severity:'warning' as const}));
    render(<MemoryRouter><AlertsCard rows={rows} canEdit acknowledge={()=>{}} busy={false}/></MemoryRouter>);
    for(const row of rows){
        expect(screen.getByText(row.detail)).toBeVisible();
        expect(screen.getByRole('link',{name:'Review '+row.subject+' and Undo'})).toHaveAttribute('href',row.href);
    }
});

it('names the reload control after settings cannot be read',async()=>{
    vi.mocked(axios.get).mockImplementation(async path=>{
        if(path.endsWith('approval-settings'))throw new Error('synthetic');
        return {data:{generation:1,core_version:'test',channel_state:'disabled'}};
    });
    render(<MemoryRouter initialEntries={['/ava-bot#operations']}><ConfirmDialogProvider><AvaBotPage named/></ConfirmDialogProvider></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Configure Apply proposed changes'}));
    expect(await screen.findByText(/Select Reload chat approval setting to try again/)).toBeVisible();
    expect(screen.getByRole('button',{name:'Reload chat approval setting'})).toBeVisible();
});
