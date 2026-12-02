// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render as renderView, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import {createMemoryRouter, Link, MemoryRouter, RouterProvider} from 'react-router-dom';
const render=(ui:React.ReactElement)=>renderView(<MemoryRouter initialEntries={[window.location.pathname+window.location.search+window.location.hash]}>{ui}</MemoryRouter>);
import AvaBotPage from './AvaBotPage';
import actualSummary from './__payloads__/avaBotSummary.json';
import {registerSettingsDraft} from '../hooks/settingsNavigation';
import {formatDateHuman} from '../utils/formatDate';

const overview=()=>screen.getByLabelText('AVA Bot overview');
const card=(name:string)=>within(overview()).getByRole('region',{name});
const figure=(region:HTMLElement,caption:string)=>within(region).getByText(caption).previousElementSibling?.textContent;

const confirmLeave=vi.hoisted(()=>vi.fn(async()=>false));
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:confirmLeave})}));
vi.mock('axios');
vi.mock('../components/avabot/BotPeople', () => ({default:()=> <p>Linked operator accounts</p>}));
vi.mock('../components/avabot/ReportsPanel', () => ({default:()=> <p>My report schedules</p>}));
vi.mock('../components/avabot/CallingControls', () => ({default:()=> <p>Calling controls</p>}));
vi.mock('../components/chat/AssistantActivity', () => ({default:()=> <p>Signed chat activity</p>}));
afterEach(()=>{cleanup();window.history.replaceState(null,'','/');});

it('opens Calling directly for an account-bound draft link',async()=>{
    window.history.replaceState(null,'','/ava-bot?draft='+ 'a'.repeat(32)+'#calling');
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,channel_state:'disabled'}});
    render(<AvaBotPage named/>);
    expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true');
    expect(screen.getByRole('radio',{name:'Actions'})).toHaveAttribute('aria-checked','true');
    expect(within(screen.getByRole('dialog',{name:'Make calls'})).getByText('Calling controls')).toBeVisible();
    window.history.replaceState(null,'','/');
});

it('offers status, Telegram setup, people, activity, reports and calling controls', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1, enabled:true, telegram_username:'TestBot',
        install_id:'install-123',core_version:'fixture', telegram_token_set:true, license_key_set:true, channel_state:'ready',
        exchange_count:2, license_state:'trial',warn:false,days_remaining:27}});
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Telegram · ready')).toBeVisible();
    expect(screen.getByRole('link',{name:'Test chat in Telegram'})).toHaveAttribute('href','https://t.me/TestBot?start=ava_test_calls');
    const extensions=screen.getAllByRole('link',{name:'Request extension'});
    expect(new Set(extensions.map(link=>link.getAttribute('href'))).size).toBe(1);
    const email=extensions[0].getAttribute('href')!;
    const draft=new URL(email);
    expect(draft.protocol).toBe('mailto:');
    expect(draft.pathname).toBe('support@jugaar.llc');
    expect(Array.from(draft.searchParams.keys()).sort()).toEqual(['body','subject']);
    expect(draft.searchParams.get('body')).toBe('Installation ID: install-123\nCore version: fixture');
    for (const [tab,label] of [['Channels','Telegram'],['People','Linked operator accounts'],['Activity','Signed chat activity'],
                              ['Reports','My report schedules']]) {
        fireEvent.click(screen.getByRole('tab',{name:tab}));
        expect(tab==='Channels'?screen.getByRole('heading',{name:'Telegram'}):screen.getByText(label)).toBeVisible();
    }
    fireEvent.click(screen.getByRole('tab',{name:'Tools'}));
    expect(screen.getByRole('heading',{name:'What AVA may do from chat'})).toBeVisible();
    fireEvent.click(await screen.findByRole('button',{name:'Configure Make calls'}));
    expect(within(screen.getByRole('dialog',{name:'Make calls'})).getByText('Calling controls')).toBeVisible();
});

it('opens both configured channel cards from the normal Channels tab',async()=>{
    const native={enabled:false,generation:1,installation_epoch:null,proactive:false,channel_state:'disabled',template_verified:false};
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false,generation:1,channels:{slack:native,whatsapp:native},
        license_state:'idle',install_id:'fixture',core_version:'fixture',channel_state:'offline'}});
    render(<AvaBotPage named/>);
    await screen.findByText('Telegram · offline');
    fireEvent.click(screen.getByRole('tab',{name:'Channels'}));
    expect(screen.getByRole('region',{name:'Telegram connection'})).toBeVisible();
    expect(screen.queryByRole('region',{name:'Slack connection'})).toBeNull();
    fireEvent.click(screen.getByRole('radio',{name:'Slack'}));
    expect(screen.getByRole('region',{name:'Slack connection'})).toBeVisible();
    expect(screen.queryByRole('region',{name:'Telegram connection'})).toBeNull();
    fireEvent.click(screen.getByRole('radio',{name:'WhatsApp'}));
    expect(screen.getByRole('region',{name:'WhatsApp connection'})).toBeVisible();
    expect(screen.getByText(/The number can be banned/i)).toBeVisible();
});
it('places the numbered extension and verification guide by the installation license field',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,enabled:false,channel_state:'offline',install_id:'fixture',core_version:'fixture'}});
    render(<AvaBotPage named/>);
    const steps=(await screen.findByText('How to get a key',{selector:'summary'})).closest('details')!;
    expect(steps).not.toHaveAttribute('open');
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
    expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true');
    expect(screen.getByRole('radio',{name:'Alerts'})).toHaveAttribute('aria-checked','true');
    fireEvent.click(await screen.findByRole('button',{name:'Configure Thresholds'}));
    fireEvent.change(screen.getByLabelText('Queue or transfer wait (seconds)'),{target:{value:'90'}});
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
    expect(await screen.findByText('No outgoing trunks were found.')).toBeVisible();
    expect(screen.getByRole('heading',{name:'Trunks'})).toHaveFocus();
    window.history.replaceState(null,'','/');
});


it('opens the optional connector drawer from #frogman for a configuration reader without enabling changes',async()=>{
    window.history.replaceState(null,'','/ava-bot#frogman');
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/frogman/settings'
        ? {version:1,enabled:false,origin:'',token_set:false}
        : {generation:1,channel_state:'disabled'}}));
    render(<AvaBotPage named capabilities={['config.read']}/>);
    expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true');
    const drawer=screen.getByRole('dialog',{name:'Full FreePBX control'});
    expect(await within(drawer).findByText('No token saved')).toBeVisible();
    expect(within(drawer).queryByRole('switch')).toBeNull();
    expect(within(drawer).queryByRole('button',{name:'Test connection'})).toBeNull();
    expect(within(drawer).getByRole('heading',{name:'1 · Connect'})).toBeVisible();
    expect(within(drawer).getByRole('heading',{name:'2 · What AVA may read'})).toBeVisible();
    expect(within(drawer).queryByRole('heading',{name:'3 · Changes AVA may propose'})).toBeNull();
    window.history.replaceState(null,'','/');
});

it('does not fetch connector configuration without configuration-read permission',()=>{
    vi.mocked(axios.get).mockClear();
    window.history.replaceState(null,'','/ava-bot#operations');
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,channel_state:'disabled'}});
    render(<AvaBotPage named capabilities={[]}/>);
    expect(screen.queryByRole('heading',{name:/FreePBX/})).toBeNull();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(axios.get).not.toHaveBeenCalledWith('/api/frogman/settings');
    window.history.replaceState(null,'','/');
});


it('reads only current membership and clears it when the selected connection changes',async()=>{
    window.history.replaceState(null,'','/ava-bot#frogman');
    const connection={version:2,enabled:true,origin:'https://pbx.example.invalid',token_set:true,trusted_ca_set:false};
    const groups={version:2,connection_version:2,groups:Object.entries({inventory_counts:2,extension_directory:1,trunk_directory:1,ring_groups:2,modules:1}).map(([id,tool_count])=>({id,tool_count,enabled:id==='ring_groups',requires_root:false}))};
    const members='/api/frogman/ring-groups/600/members';
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/frogman/settings'?connection:url==='/api/frogman/groups'?groups:url===members?{group_id:'600',members:['201','202']}:{generation:1,channel_state:'disabled'}}));
    render(<AvaBotPage named capabilities={['config.read','config.approve','calls.content']}/>);
    await screen.findByRole('switch',{name:'Enable Ring groups'});
    fireEvent.change(await screen.findByLabelText('Ring group number'),{target:{value:'600'}});
    fireEvent.click(screen.getByRole('button',{name:'Show current members'}));
    await screen.findByText('201, 202');
    expect(axios.get).toHaveBeenCalledWith(members,expect.objectContaining({params:{connection_version:2,group_version:2}}));
    expect(screen.queryByLabelText('Membership operation')).toBeNull();
    fireEvent.change(screen.getByRole('textbox',{name:'PBX HTTPS origin'}),{target:{value:'https://other.example.invalid'}});
    expect(screen.queryByText('201, 202')).toBeNull();
    expect(screen.getByText(/Select Apply Config/)).toBeVisible();
    window.history.replaceState(null,'','/');
});

it('shows four Overview cards before the license form, links chat approval to Tools and keeps seven tabs',async()=>{
    window.history.replaceState(null,'','/ava-bot');
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?{connection:{channel:'telegram',status:'online',last_report_at:'2026-11-28T10:00:00Z'},today:{requests:7,replies_delivered:6},lifetime:{requests:20,replies_delivered:18},approvals:{enabled:false,used_today:3,limit:5,undo_available:true,undo_expires_at:'2026-11-28T10:10:00Z'},license:{state:'trial',expires_at:null}}:path.endsWith('approval-settings')?{enabled:false,version:7}:{generation:1,channel_state:'ready',last_seen_at:1764000000,exchange_count:8,activity_today:99,license_state:'trial',days_remaining:12,install_id:'fixture',core_version:'fixture'}}));
    render(<AvaBotPage named/>);
    await waitFor(()=>expect(figure(card('Chat today'),'Requests')).toBe('7'));
    expect(figure(card('Chat today'),'Replies delivered')).toBe('6');
    expect(figure(card('Chat approval'),'Used today')).toBe('3 / 5');
    expect(figure(card('Chat approval'),'Status')).toBe('Off');
    expect(card('Chat approval')).toHaveTextContent(/Undo open until \d{1,2}:\d{2}/);
    expect(card('Chat approval')).not.toHaveTextContent('2026-11-28T');
    expect(within(overview()).queryAllByRole('button',{name:/help|about/i})).toEqual([]);
    expect(screen.getAllByRole('tab').map(tab=>tab.textContent)).toEqual(['Overview','Channels','Tools','Profile','People','Activity','Reports']);
    const cards=screen.getByLabelText('AVA Bot overview');
    const license=screen.getByLabelText('License key');
    expect(cards.compareDocumentPosition(license)&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText(/Linked administrators can apply any proposed change/)).toBeNull();
    expect(screen.queryByRole('button',{name:'Turn on chat approval'})).toBeNull();
    expect(screen.getByRole('link',{name:'Enter a license key'})).toHaveAttribute('href','#ava-license');
    expect(card('Connection')).toHaveTextContent(/Last report \d+ (s|min|h|d) ago/);
    expect(figure(card('Connection'),'Status')).toBe('Online');
    expect(cards).not.toHaveTextContent('99');
    fireEvent.click(within(card('Chat approval')).getByRole('button',{name:'Change under Tools →'}));
    await waitFor(()=>expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true'));
    expect(screen.getByRole('radio',{name:'Actions'})).toHaveAttribute('aria-checked','true');
});


it('omits unknown daily figures while keeping accurate all-time replies and retry without taking an action',async()=>{
    window.history.replaceState(null,'','/ava-bot');
    vi.mocked(axios.post).mockClear();vi.mocked(axios.put).mockClear();
    vi.mocked(axios.get).mockImplementation(async path=>({data:path.endsWith('approval-settings')?{enabled:false,version:7}:{generation:1,channel_state:'offline',license_state:null,exchange_count:8}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByRole('button',{name:'Retry optional installation'})).toBeVisible();
    expect(card('Connection')).not.toHaveTextContent('Last report');
    expect(card('Connection')).toHaveTextContent('Service has not reported recently');
    expect(card('Chat today')).toHaveTextContent('All time: 8 replies delivered');
    expect(screen.getByLabelText('AVA Bot overview')).not.toHaveTextContent('Unavailable');
    expect(screen.getByRole('button',{name:'Refresh bot status'})).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();expect(axios.put).not.toHaveBeenCalled();
});


it('keeps zero UTC-day counts separate from all-time totals and reports an indistinguishable request count',async()=>{
    const summary={connection:{channel:'telegram',status:'offline',last_report_at:null},today:{requests:null,replies_delivered:0},lifetime:{requests:null,replies_delivered:398},approvals:{enabled:false,used_today:0,limit:5,undo_available:false,undo_expires_at:null},license:{state:'awaiting',expires_at:null}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'offline'}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Requests are not separately counted.')).toBeVisible();
    expect(figure(card('Chat today'),'Replies delivered')).toBe('0');
    expect(figure(card('Chat today'),'Requests')).toBe('—');
    expect(screen.getByText('All time: 398 replies delivered')).toBeVisible();
    expect(card('Chat approval')).toHaveTextContent('No active undo window');
});

it('shows replies delivered today from the B9 field over the legacy null',async()=>{
    const summary={connection:{channel:'telegram',status:'online',last_report_at:null},today:{requests:4,replies_delivered:null},replies_delivered_today:3,lifetime:{requests:9,replies_delivered:8},approvals:{enabled:true,used_today:1,limit:5,undo_available:false,undo_expires_at:null},license:{state:'licensed',expires_at:null}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:true,version:1}:{generation:1,channel_state:'ready'}}));
    render(<AvaBotPage named/>);
    await waitFor(()=>expect(figure(card('Chat today'),'Replies delivered')).toBe('3'));
    expect(figure(card('Chat today'),'Requests')).toBe('4');
    expect(card('Chat today')).toHaveTextContent('All time: 9 requests · 8 replies delivered');
});


it.each(['online','offline','not_installed'])('shows summary connection %s and the licensed expiry from the contract',async connection=>{
    const summary={connection:{channel:'telegram',status:connection,last_report_at:null},today:{requests:0,replies_delivered:0},lifetime:{requests:412,replies_delivered:398},approvals:{enabled:false,used_today:0,limit:5,undo_available:false,undo_expires_at:null},license:{state:'licensed',expires_at:'2027-01-01T00:00:00Z'}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'ready'}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Telegram · '+connection.replace(/_/g,' '))).toBeVisible();
    expect(figure(card('License'),'Status')).toBe('Licensed');
    expect(card('License')).toHaveTextContent('Expires about '+formatDateHuman('2027-01-01T00:00:00Z'));
});


it.each(Object.entries(actualSummary))('renders the captured summary response %s without changing its meaning',async (_scenario, summary)=>{
    window.history.replaceState(null,'','/ava-bot');
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'ready',license_state:'trial',days_remaining:27}}));
    render(<AvaBotPage named/>);
    await waitFor(()=>expect(figure(card('Chat today'),'Requests')).toBe(String(summary.today.requests)));
    const chat=card('Chat today');
    expect(chat).not.toHaveTextContent('null');
    if(summary.lifetime.replies_delivered!==null) expect(chat).toHaveTextContent(summary.lifetime.replies_delivered+' replies delivered');
    const approval=card('Chat approval');
    expect(figure(approval,'Used today')).toBe(summary.approvals.used_today+' / '+summary.approvals.limit);
    if(summary.approvals.undo_available) expect(approval).toHaveTextContent(/Undo open until \d{1,2}:\d{2}/);
    const license=card('License');
    if(summary.license.state==='grace') expect(license).toHaveTextContent('Licence expired · grace until about '+formatDateHuman(summary.license.expires_at!));
    else expect(figure(license,'Status')?.toLowerCase()).toBe(String(summary.license.state).toLowerCase());
    if(summary.license.expires_at && summary.license.state!=='grace') expect(license).toHaveTextContent('Expires about '+formatDateHuman(summary.license.expires_at));
    const connection=card('Connection');
    expect(connection).not.toHaveTextContent('null');
    if(summary.connection.channel===null) expect(within(connection).getByText('No channel configured')).toBeVisible();
    expect(figure(connection,'Status')?.toLowerCase()).toBe(summary.license.state==='expired' ? 'licence expired, data kept' : summary.connection.status.replace(/_/g,' '));
    expect(axios.post).not.toHaveBeenCalled();
});

it('shows retained removal and offers explicit reinstall without opening fresh onboarding',async()=>{
    const summary={...actualSummary.zero_today_lifetime,connection:{channel:'telegram',status:'not_installed',last_report_at:null,data_kept:true},
        onboarding:{last_step:2,completed_at:null}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'offline',first_connected_at:1}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByRole('button',{name:'Reinstall AVA Bot'})).toBeVisible();
    expect(screen.getByText('Telegram · Not installed, data kept')).toBeVisible();
    expect(screen.queryByRole('button',{name:'Retry optional installation'})).not.toBeInTheDocument();
});

it('shows expired retained data and offers Remove and Enter a key',async()=>{
    const summary={...actualSummary.zero_today_lifetime,license:{state:'expired',expires_at:null}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'offline',first_connected_at:1}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Telegram · Licence expired, data kept')).toBeVisible();
    expect(screen.getByRole('button',{name:'Remove'})).toBeVisible();
    expect(screen.getByRole('link',{name:'Enter a key'})).toHaveAttribute('href','#ava-license');
});

it.each(['online','offline'])('describes the grace deadline without overriding the actual %s connection',async connection=>{
    window.history.replaceState(null,'','/ava-bot');
    const summary={...actualSummary.grace,connection:{...actualSummary.grace.connection,status:connection}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'ready',license_state:'grace'}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Licence expired · grace until about '+formatDateHuman(summary.license.expires_at!))).toBeVisible();
    const license=card('License');
    const readiness=document.querySelector('[data-readiness]')!;
    expect(readiness.textContent).toMatch(new RegExp('^Telegram · '+connection+'·\\s*Chat approval'));
    expect(readiness).not.toHaveTextContent('ready');
    expect(license).toHaveTextContent(connection==='online'?'Bot remains connected during grace.':'Bot connection: offline');
    if(connection==='offline')expect(license).not.toHaveTextContent('remains connected');
});
it('keeps an unavailable grace deadline explicit',async()=>{
    window.history.replaceState(null,'','/ava-bot');
    const summary={...actualSummary.grace,license:{state:'grace',expires_at:null}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'ready'}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Licence expired · grace end unavailable')).toBeVisible();
    expect(card('License')).not.toHaveTextContent('null');
});
it.each([{named:true,capabilities:['config.read'],visible:true},{named:false,capabilities:['config.read'],visible:false},{named:true,capabilities:[],visible:false}])('handles a mounted phone-lines navigation with existing access $visible',async access=>{
    vi.clearAllMocks();
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/chat/phone-lines'?{version:1,coverage:'known',lines:[],reason:null}:path==='/api/ava-bot/summary'?actualSummary.not_installed:{generation:1,channel_state:'disabled'}}));
    const router=createMemoryRouter([{path:'/ava-bot',element:<><Link to="/ava-bot#phone-lines">Phone-lines link</Link><AvaBotPage named={access.named} capabilities={access.capabilities}/></>}],{initialEntries:['/ava-bot']});
    renderView(<RouterProvider router={router}/>);
    expect(screen.getByRole('tab',{name:'Overview'})).toHaveAttribute('aria-selected','true');
    fireEvent.click(screen.getByRole('link',{name:'Phone-lines link'}));
    await waitFor(()=>expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true'));
    expect(screen.getByRole('radio',{name:'Alerts'})).toHaveAttribute('aria-checked','true');
    if(access.visible){expect(await screen.findByRole('heading',{name:'Trunks'})).toHaveFocus();}
    else{expect(screen.queryByRole('table')).toBeNull();expect(vi.mocked(axios.get).mock.calls.some(([path])=>path==='/api/chat/phone-lines')).toBe(false);}
    fireEvent.click(screen.getByRole('tab',{name:'Overview'}));
    await waitFor(()=>expect(screen.getByRole('tab',{name:'Overview'})).toHaveAttribute('aria-selected','true'));
    fireEvent.click(screen.getByRole('button',{name:'Refresh bot status'}));
    await waitFor(()=>expect(screen.getByRole('tab',{name:'Overview'})).toHaveAttribute('aria-selected','true'));
    expect(axios.post).not.toHaveBeenCalled();expect(axios.put).not.toHaveBeenCalled();
});
it('keeps a profile draft when mounted hash navigation is declined',async()=>{
    confirmLeave.mockClear();confirmLeave.mockResolvedValue(false);
    const profile={bot_name:'',business_name:'',description:'',hours:'',time_zone:'',escalation_contact:'',escalation_method:'',tone:'',language:''};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/chat/business-profile'?{version:'first',profile,templates:{neutral:['Hello from {name}.','Hello from {name} for {business}.']}}:{generation:1,channel_state:'disabled'}}));
    const router=createMemoryRouter([{path:'/ava-bot',element:<><Link to="/ava-bot#phone-lines">Phone-lines link</Link><AvaBotPage named capabilities={['config.read']}/></>}],{initialEntries:['/ava-bot']});
    renderView(<RouterProvider router={router}/>);
    fireEvent.click(screen.getByRole('tab',{name:'Profile'}));
    fireEvent.change(await screen.findByLabelText('Bot name'),{target:{value:'Pip'}});
    fireEvent.click(screen.getByRole('link',{name:'Phone-lines link'}));
    await waitFor(()=>expect(confirmLeave).toHaveBeenCalled());
    expect(screen.getByLabelText('Bot name')).toHaveValue('Pip');
    expect(screen.getByRole('tab',{name:'Profile'})).toHaveAttribute('aria-selected','true');
});

it('refuses a hash-driven tab change while a settings save is active',async()=>{
    confirmLeave.mockClear();
    vi.mocked(axios.get).mockResolvedValue({data:{generation:1,channel_state:'disabled'}});
    const router=createMemoryRouter([{path:'/ava-bot',element:<><Link to="/ava-bot#phone-lines">Phone-lines link</Link><AvaBotPage named capabilities={['config.read']}/></>}],{initialEntries:['/ava-bot#calling']});
    renderView(<RouterProvider router={router}/>);
    const unregister=registerSettingsDraft(Symbol(),{pending:()=>true,writing:()=>true});
    try{
        fireEvent.click(screen.getByRole('link',{name:'Phone-lines link'}));
        await waitFor(()=>expect(router.state.location.hash).toBe('#phone-lines'));
        expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true');
        expect(screen.getByRole('radio',{name:'Actions'})).toHaveAttribute('aria-checked','true');
        expect(screen.getByRole('dialog',{name:'Make calls'})).toBeVisible();
        expect(confirmLeave).not.toHaveBeenCalled();
    }finally{unregister();}
});

it('keeps the licence block to a status line, the key field and actions, with the guide closed',async()=>{
    window.history.replaceState(null,'','/ava-bot');
    const summary={...actualSummary.not_installed,license:{state:'trial',expires_at:'2026-12-29T00:00:00Z'}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path.endsWith('approval-settings')?{enabled:false,version:1}
        :{generation:1,channel_state:'ready',license_state:'trial',days_remaining:30,install_id:'fixture',core_version:'fixture'}}));
    render(<AvaBotPage named/>);
    const block=await screen.findByRole('region',{name:'Trial and license'});
    expect(await within(block).findByText('Trial · 30 days left · ends '+formatDateHuman('2026-12-29T00:00:00Z'))).toBeVisible();
    expect(within(block).getByLabelText('License key')).toBeVisible();
    expect(within(block).getByRole('button',{name:'Save license key'})).toBeVisible();
    expect(within(block).getByRole('link',{name:'Request extension'})).toBeVisible();
    expect(within(block).getByText('How to get a key',{selector:'summary'}).closest('details')).not.toHaveAttribute('open');
    expect(within(block).queryByText('Enter an AVA Bot license',{selector:'summary'})).toBeNull();
});

it('shows the agent beside the bot and offers retry when only the agent did not install',async()=>{
    window.history.replaceState(null,'','/ava-bot');
    vi.mocked(axios.post).mockReset();
    const summary={connection:{channel:'telegram',status:'online',last_report_at:null},today:{requests:0,replies_delivered:null},lifetime:{requests:null,replies_delivered:0},
        approvals:{enabled:false,used_today:0,limit:5,undo_available:false,undo_expires_at:null},license:{state:'trial',expires_at:null},
        agent:{status:'not_installed',install_error:'failed',install_error_detail:'The assistant image could not be built on this server.',last_report_at:null}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:path==='/api/assistant/agent'?{enabled:false}
        :path.endsWith('approval-settings')?{enabled:false,version:1}:path.startsWith('/api/system/host-network')?null:{generation:1,channel_state:'ready',installation_epoch:1}}));
    vi.mocked(axios.post).mockResolvedValue({data:{status:'running',agent:{status:'installing'}}});
    render(<AvaBotPage named/>);
    expect(await within(card('Connection')).findByText('Agent: not installed')).toBeVisible();
    expect(card('Connection')).toHaveTextContent('AVA Bot is on; the assistant upgrade did not install.');
    expect(card('Connection')).toHaveTextContent('The assistant image could not be built on this server.');
    fireEvent.click(screen.getByRole('button',{name:'Retry optional installation'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/bot/retry',{}));
    expect(await screen.findByText(/The assistant upgrade installs in the background/)).toBeVisible();
});

it('offers repair after a failed package refresh while the previous package remains online', async () => {
    window.history.replaceState(null, '', '/ava-bot');
    vi.mocked(axios.post).mockReset().mockResolvedValue({data:{status:'running'}});
    const summary = {...actualSummary.not_installed,
        connection:{channel:'telegram',status:'online',last_report_at:null,install_error:'failed',install_error_detail:'Package refresh failed.'},
        agent:{status:'online',lane:'enabled'}};
    vi.mocked(axios.get).mockImplementation(async path => ({data:path === '/api/ava-bot/summary' ? summary
        : path.endsWith('approval-settings') ? {enabled:false,version:1} : {generation:1,channel_state:'ready',installation_epoch:1}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Package refresh failed.')).toBeVisible();
    expect(card('Connection')).toHaveTextContent('Online');
    fireEvent.click(screen.getByRole('button',{name:'Retry optional installation'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/bot/retry',{}));
});

it('offers the agent switch under Tools only where the agent exists',async()=>{
    window.history.replaceState(null,'','/ava-bot#operations');
    const summary=(status:string)=>({connection:{channel:'telegram',status:'online',last_report_at:null},today:{requests:0,replies_delivered:null},lifetime:{requests:null,replies_delivered:0},
        approvals:{enabled:false,used_today:0,limit:5,undo_available:false,undo_expires_at:null},license:{state:'trial',expires_at:null},agent:{status}});
    for (const [status,shown] of [['online',true],['unavailable',false]] as const) {
        vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary(status):path==='/api/assistant/agent'?{enabled:false}
            :path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:'ready'}}));
        render(<AvaBotPage named capabilities={['config.read']}/>);
        await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/ava-bot/summary'));
        if(shown) expect(await screen.findByLabelText('Use the AVA agent')).not.toBeChecked();
        else { await screen.findByRole('radio',{name:'Actions'}); expect(screen.queryByLabelText('Use the AVA agent')).toBeNull(); }
        cleanup();
    }
});

it('preserves the installer refusal and recovery reading after Retry without claiming a service stopped', async () => {
    window.history.replaceState(null, '', '/ava-bot');
    const reading = 'The update did not change AVA Bot. The current bot and agent keep running. For pre-release recovery, follow UPGRADE_8.md: return to the previous revision, then update through Updates or the current CLI.';
    const summary = {connection:{channel:'telegram',status:'online',last_report_at:null},today:{requests:0},lifetime:{replies_delivered:0},
        approvals:{enabled:false,used_today:0,limit:5,undo_available:false},license:{state:'trial'},agent:{status:'offline'}};
    vi.mocked(axios.get).mockImplementation(async path => ({data:path === '/api/ava-bot/summary' ? summary
        : path.endsWith('approval-settings') ? {enabled:false,version:1} : path.startsWith('/api/system/host-network') ? null
        : {generation:1,channel_state:'ready',installation_epoch:1}}));
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.post).mockRejectedValue({response:{status:503,data:{detail:reading}}});
    render(<AvaBotPage named/>);
    fireEvent.click(await screen.findByRole('button',{name:'Retry optional installation'}));
    expect(await screen.findByText(reading)).toBeVisible();
    expect(card('Connection')).toHaveTextContent('Online');
});

it.each(['online','offline'])('shows an off lane with %s channels and one explicit opt-in action, without repair or changing Tools', async connection => {
    window.history.replaceState(null, '', '/ava-bot');
    vi.mocked(axios.post).mockReset().mockResolvedValue({data:{status:'installing'}});
    const summary = {connection:{channel:'telegram',status:'online',last_report_at:null,install_error:'failed'},today:{requests:0},lifetime:{replies_delivered:0},
        approvals:{enabled:false,used_today:0,limit:5,undo_available:false},license:{state:'trial'},agent:{status:'offline',lane:'off'}};
    summary.connection.status=connection;
    vi.mocked(axios.get).mockImplementation(async path => ({data:path === '/api/ava-bot/summary' ? summary
        : path.endsWith('approval-settings') ? {enabled:false,version:1} : {generation:1,channel_state:connection==='online'?'ready':'offline',installation_epoch:1}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText('Agent lane: off')).toBeVisible();
    expect(screen.queryByRole('button',{name:'Retry optional installation'})).toBeNull();
    const action=screen.getByRole('button',{name:'Turn on the agent lane'});
    expect(screen.getAllByRole('button',{name:'Turn on the agent lane'})).toHaveLength(1);
    fireEvent.click(action);
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/bot/retry',{enable_harness:true}));
    expect(axios.put).not.toHaveBeenCalledWith('/api/assistant/agent',expect.anything());
});

it('shows the verified clock pause without claiming the channel is online',async()=>{
    const summary={...actualSummary.offline,connection:{...actualSummary.offline.connection,status:'not_ready',
        clock:{reason:'clock_moved_back',resume_at:'2026-12-02T12:30:00+00:00'}}};
    vi.mocked(axios.get).mockImplementation(async url=>({data:String(url).endsWith('/summary')?summary:
        {generation:1,enabled:true,channel_state:'ready',channels:{},install_id:'a'.repeat(32)}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText(/The server clock moved back; chat resumes at/)).toBeVisible();
    expect(figure(card('Connection'),'Status')).toBe('Not ready');
});

it.each([
    ['health_time_missing','validated_marker','Health signing-time file is missing',true],
    ['health_time_missing','private_backup','Health signing-time file is missing',false],
    ['health_time_corrupt','private_backup','Health signing-time metadata is damaged',false],
] as const)('shows fixed signing guidance for %s/%s',async(reason,repair,message,canRepair)=>{
    const summary={...actualSummary.offline,connection:{...actualSummary.offline.connection,status:'not_ready',signing:{reason,repair}}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:
        {generation:1,enabled:true,channel_state:'ready',channels:{},install_id:'a'.repeat(32)}}));
    render(<AvaBotPage named/>);
    expect(await screen.findByText(new RegExp(message))).toBeVisible();
    expect(figure(card('Connection'),'Status')).toBe('Not ready');
    if(canRepair) expect(screen.getByText(/python -m ava_bot.pairing --repair-health-time/)).toBeVisible();
    else {
        expect(screen.queryByText(/python -m ava_bot.pairing --repair-health-time/)).not.toBeInTheDocument();
        expect(screen.getByText(/Restore the original private backup/)).toBeVisible();
    }
});


it('renders the exact paused retry conflict and keeps the pause visible without another Retry',async()=>{
    const pause='Chat is paused. Complete the clock or signing-metadata recovery shown under AVA Bot Connection before retrying.';
    let paused=false;
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    const summary={...actualSummary.offline,connection:{...actualSummary.offline.connection,status:'not_ready',
        clock:{reason:'clock_moved_back',resume_at:'2026-12-02T12:30:00+00:00'}},agent:{status:'online',lane:'enabled'}};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/ava-bot/summary'?summary:
        path.endsWith('approval-settings')?{enabled:false,version:1}:{generation:1,channel_state:paused?'ready':'offline',installation_epoch:1}}));
    vi.mocked(axios.post).mockImplementation(async()=>{paused=true;throw {response:{status:409,data:{detail:pause}}};});
    render(<AvaBotPage named/>);
    fireEvent.click(await screen.findByRole('button',{name:'Retry optional installation'}));
    expect(await screen.findByText(pause)).toBeVisible();
    expect(screen.getByText(/The server clock moved back; chat resumes at/)).toBeVisible();
    await waitFor(()=>expect(screen.queryByRole('button',{name:'Retry optional installation'})).toBeNull());
});
