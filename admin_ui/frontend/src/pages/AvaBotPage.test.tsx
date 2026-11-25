// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AvaBotPage from './AvaBotPage';

const confirmLeave=vi.hoisted(()=>vi.fn(async()=>false));
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:confirmLeave})}));
vi.mock('axios');
vi.mock('../components/avabot/ChatOperations',()=>({default:()=> <p>Existing Asterisk operations</p>}));
vi.mock('../components/avabot/BotPeople', () => ({default:()=> <p>Linked operator accounts</p>}));
vi.mock('../components/avabot/ReportsPanel', () => ({default:()=> <p>My report schedules</p>}));
vi.mock('../components/avabot/CallingControls', () => ({default:()=> <p>Calling controls</p>}));
vi.mock('../components/chat/AssistantActivity', () => ({default:()=> <p>Signed chat activity</p>}));
afterEach(cleanup);

it('opens Calling directly for an account-bound draft link',async()=>{
    window.history.replaceState(null,'','/ava-bot?draft='+ 'a'.repeat(32)+'#calling');
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,channel_state:'disabled'}});
    render(<AvaBotPage named/>);
    expect(screen.getByRole('tab',{name:'Calling'})).toHaveAttribute('aria-selected','true');
    expect(screen.getByText('Calling controls')).toBeVisible();
    window.history.replaceState(null,'','/');
});

it('offers status, Telegram setup, people, activity, reports and calling controls', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1, enabled:true, telegram_username:'TestBot',
        install_id:'install-123',core_version:'fixture', telegram_token_set:true, license_key_set:true, channel_state:'ready',
        exchange_count:2, license_state:'trial',warn:false,days_remaining:27}});
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Telegram · ready')).toBeVisible();
    expect(screen.getByRole('link',{name:'Test chat in Telegram'})).toHaveAttribute('href','https://t.me/TestBot?start=ava_test_calls');
    const email=screen.getByRole('link',{name:'Request extension'}).getAttribute('href')!;
    const draft=new URL(email);
    expect(draft.protocol).toBe('mailto:');
    expect(draft.pathname).toBe('support@jugaar.llc');
    expect(Array.from(draft.searchParams.keys()).sort()).toEqual(['body','subject']);
    expect(draft.searchParams.get('body')).toBe('Installation ID: install-123\nCore version: fixture');
    for (const [tab,label] of [['Channels','Telegram'],['People','Linked operator accounts'],['Activity','Signed chat activity'],
                              ['Calling','Calling controls'],['Reports','My report schedules']]) {
        fireEvent.click(screen.getByRole('tab',{name:tab}));
        expect(tab==='Channels'?screen.getByRole('heading',{name:'Telegram'}):screen.getByText(label)).toBeVisible();
    }
});

it('opens both configured channel cards from the normal Channels tab',async()=>{
    const native={enabled:false,generation:1,installation_epoch:null,proactive:false,channel_state:'disabled',template_verified:false};
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false,generation:1,channels:{slack:native,whatsapp:native},
        license_state:'idle',install_id:'fixture',core_version:'fixture',channel_state:'offline'}});
    render(<AvaBotPage named/>);
    await screen.findByText('Telegram · offline');
    fireEvent.click(screen.getByRole('tab',{name:'Channels'}));
    expect(screen.getByRole('region',{name:'Slack connection'})).toBeVisible();
    expect(screen.getByRole('region',{name:'WhatsApp connection'})).toBeVisible();
    expect(screen.getByText(/The number can be banned/i)).toBeVisible();
});
it('places the numbered extension and verification guide by the installation license field',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,enabled:false,channel_state:'offline',install_id:'fixture',core_version:'fixture'}});
    render(<AvaBotPage named/>);
    const steps=(await screen.findByText('Enter an AVA Bot license',{selector:'summary'})).closest('details')!;
    expect(steps.querySelectorAll('ol > li')).toHaveLength(7);
    expect(steps).toHaveTextContent('Save license key');
});

it('keeps a profile draft while an operator reviews a tab change',async()=>{
    const profile={bot_name:'',business_name:'',description:'',hours:'',time_zone:'',escalation_contact:'',escalation_method:'',tone:'',language:''};
    const templates={neutral:['Hello from {name}.','Hello from {name} for {business}.']};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/chat/business-profile'
        ? {version:'first',profile,templates} : {generation:1,channel_state:'ready'}}));
    render(<AvaBotPage named/>);
    fireEvent.click(screen.getByRole('tab',{name:'Profile'}));
    fireEvent.change(await screen.findByLabelText('Bot name'),{target:{value:'Pip'}});
    fireEvent.click(screen.getByRole('tab',{name:'Channels'}));
    expect(confirmLeave).toHaveBeenCalled();
    expect(screen.getByLabelText('Bot name')).toHaveValue('Pip');
});

it('opens Alerts from its deep link and keeps unsaved rule edits on a tab change',async()=>{
    window.history.replaceState(null,'','/ava-bot#alerts');
    const alert={version:1,enabled:{caller_waiting:true},selected_extensions:[],eligible_extensions:[],extensions_available:true,
        kinds:[{id:'caller_waiting',label:'Caller waiting',available:true,guidance:'Known queue entry only.'}],
        thresholds:{line_hold:60,offline_hold:60,recovery_hold:60,failure_count:3,failure_window:300,wait_hold:60,volume_min:10,volume_ratio:3,baseline_samples:7,repeat_count:5,repeat_window:600}};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/chat/alert-settings'?alert:{generation:1,channel_state:'ready'}}));
    render(<AvaBotPage named/>);
    expect(screen.getByRole('tab',{name:'Alerts'})).toHaveAttribute('aria-selected','true');
    fireEvent.change(await screen.findByLabelText('Queue or transfer wait (seconds)'),{target:{value:'90'}});
    fireEvent.click(screen.getByRole('tab',{name:'Channels'}));
    expect(confirmLeave).toHaveBeenCalledWith(expect.objectContaining({description:'Your alert rules have unsaved edits.'}));
    expect(screen.getByLabelText('Queue or transfer wait (seconds)')).toHaveValue(90);
    window.history.replaceState(null,'','/');
});

it('opens and focuses verified phone lines from the Home link',async()=>{
    window.history.replaceState(null,'','/ava-bot#phone-lines');
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/chat/phone-lines'
        ? {version:1,coverage:'known',lines:[],reason:null}
        : {generation:1,channel_state:'disabled'}}));
    render(<AvaBotPage named capabilities={['config.read','config.approve']}/>);
    expect(await screen.findByText('No outgoing phone lines were found.')).toBeVisible();
    expect(screen.getByRole('heading',{name:'Phone lines'})).toHaveFocus();
    window.history.replaceState(null,'','/');
});


it('places the optional connector under Operations for a configuration reader without enabling changes',async()=>{
    window.history.replaceState(null,'','/ava-bot#frogman');
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/frogman/settings'
        ? {version:1,enabled:false,origin:'',token_set:false}
        : {generation:1,channel_state:'disabled'}}));
    render(<AvaBotPage named capabilities={['config.read']}/>);
    expect(screen.getByRole('tab',{name:'Operations'})).toHaveAttribute('aria-selected','true');
    expect(await screen.findByText('No token saved')).toBeVisible();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByRole('button',{name:'Test connection'})).toBeNull();
    window.history.replaceState(null,'','/');
});

it('does not fetch connector configuration without configuration-read permission',()=>{
    vi.mocked(axios.get).mockClear();
    window.history.replaceState(null,'','/ava-bot#operations');
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,channel_state:'disabled'}});
    render(<AvaBotPage named capabilities={[]}/>);
    expect(screen.queryByRole('heading',{name:/Optional FreePBX connector/})).toBeNull();
    expect(axios.get).not.toHaveBeenCalledWith('/api/frogman/settings');
    window.history.replaceState(null,'','/');
});


it('binds the ordinary Operations preview to stable saved connection and group state',async()=>{
    window.history.replaceState(null,'','/ava-bot#frogman');
    const connection={version:2,enabled:true,origin:'https://pbx.example.invalid',token_set:true};
    const groups={version:2,connection_version:2,groups:Object.entries({inventory_counts:2,extension_directory:1,trunk_directory:1,ring_groups:2,modules:1}).map(([id,tool_count])=>({id,tool_count,enabled:['extension_directory','ring_groups'].includes(id),requires_root:false}))};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/frogman/settings'?connection:url==='/api/frogman/groups'?groups:{generation:1,channel_state:'disabled'}}));
    vi.mocked(axios.post).mockResolvedValue({data:{state:'preview',untrusted:true,preview:{dry_run:true,message:'Would add fixture member.',preview:{ringgroup:'600',description:'Fixture group',current_members:['201'],new_members:['201','202']}},manual_steps:[],limitations:''}});
    render(<AvaBotPage named capabilities={['config.read','config.approve','calls.content']}/>);
    fireEvent.change(await screen.findByLabelText('Membership operation'),{target:{value:'add'}});
    fireEvent.change(screen.getByLabelText('Ring group number'),{target:{value:'600'}});
    fireEvent.change(screen.getByLabelText('Member extension'),{target:{value:'202'}});
    const button=screen.getByRole('button',{name:'Get membership preview'});
    await screen.findByRole('switch',{name:'Enable Ring groups'});
    fireEvent.click(button);
    await screen.findByText(/Would add fixture member/);
    expect(axios.post).toHaveBeenLastCalledWith('/api/frogman/ring-groups/preview',{operation:'add',group_id:'600',member:'202',connection_version:2,group_version:2},expect.anything());
    fireEvent.change(screen.getByRole('textbox',{name:'PBX HTTPS origin'}),{target:{value:'https://other.example.invalid'}});
    expect(screen.queryByText(/Would add fixture member/)).toBeNull();
    expect(button).toBeDisabled();
    expect(screen.getByRole('switch',{name:'Enable Ring groups'})).toBeDisabled();
    window.history.replaceState(null,'','/');
});
