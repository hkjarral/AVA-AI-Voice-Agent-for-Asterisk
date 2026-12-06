// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import axios from 'axios';
import NativeChannelSettings from './NativeChannelSettings';

vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
const base={enabled:false,generation:1,installation_epoch:null,proactive:false,channel_state:'awaiting_connection',template_verified:false};
it('separates Slack reply scopes from proactive permission and preserves saved credentials',async()=>{
    const refresh=vi.fn();
    render(<NativeChannelSettings channel="slack" status={{...base,app_token_set:true,bot_token_set:true,
        team_id:'T123',app_id:'A234',bot_user_id:'U345'}} refresh={refresh}/>);
    fireEvent.click(screen.getByText('Connect a Slack workspace',{selector:'summary'}));
    const guide=screen.getByText('Connect a Slack workspace',{selector:'summary'}).closest('details')!;
    expect(guide).toHaveTextContent('manifest');
    expect(screen.getAllByText('connections:write')[0]).toBeVisible();
    fireEvent.click(screen.getByRole('checkbox',{name:'Enable Slack'}));
    vi.mocked(axios.put).mockResolvedValue({});
    fireEvent.click(screen.getByRole('button',{name:'Save Slack settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/bot/channels/slack',
        expect.objectContaining({expected:1,enabled:true})));
    expect(vi.mocked(axios.put).mock.calls[0][1]).not.toHaveProperty('bot_token');
    expect(refresh).toHaveBeenCalled();
});
it('keeps the unofficial pairing warning visible, requires consent, and labels Cloud verification',async()=>{
    render(<NativeChannelSettings channel="whatsapp" status={{...base,mode:'WHATSAPP-BAILEYS',api_key_set:true,
        url:'https://evolution.invalid',instance:'fixture',sending_number:'12025550123'}} refresh={vi.fn()}/>);
    expect(screen.getByText(/number can be banned/i)).toBeVisible();
    fireEvent.click(screen.getByRole('checkbox',{name:'Enable WhatsApp'}));
    expect(screen.getByRole('button',{name:'Save WhatsApp settings'})).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox',{name:/acknowledge/i}));
    expect(screen.getByRole('button',{name:'Save WhatsApp settings'})).toBeEnabled();
    fireEvent.change(screen.getByLabelText('Connection mode'),{target:{value:'WHATSAPP-BUSINESS'}});
    expect(screen.getByText(/has not been exercised against a live Meta account/i)).toBeVisible();
    expect(screen.getByText(/Expose and secure Meta’s webhook/)).toBeVisible();
    expect(screen.queryByRole('button',{name:/pairing image/i})).toBeNull();
});
it('requests a pairing image only after an administrator opens pairing for a saved linked-device configuration',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{png:'iVBORfixture',expires_at:Date.now()/1000+40}});
    render(<NativeChannelSettings channel="whatsapp" status={{...base,mode:'WHATSAPP-BAILEYS',enabled:true,risk_acknowledged:true}} refresh={vi.fn()}/>);
    expect(axios.get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Show pairing image'}));
    expect(await screen.findByAltText('WhatsApp linked-device pairing code')).toBeVisible();
    expect(axios.get).toHaveBeenCalledWith('/api/chat/bot/channels/whatsapp/qr',expect.anything());
    fireEvent.click(screen.getByRole('button',{name:'Hide pairing image'}));
    expect(screen.queryByRole('img')).toBeNull();
});
it('requires a zero-parameter Cloud notification acknowledgement and clears all template fields together',async()=>{
    const fixture={...base,enabled:true,mode:'WHATSAPP-BUSINESS',api_key_set:true,url:'https://evolution.invalid',
        instance:'fixture',sending_number:'12025550123'};
    vi.mocked(axios.put).mockResolvedValue({});
    render(<NativeChannelSettings channel="whatsapp" status={fixture} refresh={vi.fn()}/>);
    fireEvent.change(screen.getByLabelText('Approved template name'),{target:{value:'report_notice'}});
    fireEvent.change(screen.getByLabelText('Template language'),{target:{value:'en_US'}});
    expect(screen.getByRole('button',{name:'Save WhatsApp settings'})).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox',{name:/no variables/i}));
    fireEvent.click(screen.getByRole('button',{name:'Save WhatsApp settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/bot/channels/whatsapp',expect.objectContaining({
        template_name:'report_notice',template_language:'en_US',template_layout:'report_notice_no_parameters'})));
    fireEvent.change(screen.getByLabelText('Approved template name'),{target:{value:''}});
    fireEvent.change(screen.getByLabelText('Template language'),{target:{value:''}});
    fireEvent.click(screen.getByRole('button',{name:'Save WhatsApp settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/bot/channels/whatsapp',expect.objectContaining({
        template_name:null,template_language:null,template_layout:null})));
});
it('shows explicit operator commands for the local profile and saves only its internal origin',async()=>{
    vi.mocked(axios.put).mockResolvedValue({});
    render(<NativeChannelSettings channel="whatsapp" status={{...base,api_key_set:true,instance:'fixture',sending_number:'12025550123'}} refresh={vi.fn()}/>);
    fireEvent.change(screen.getByLabelText('Evolution hosting'),{target:{value:'local'}});
    const guide=screen.getByText('Prepare a local Evolution instance',{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(3);
    expect(guide).toHaveTextContent('Start WhatsApp');
    expect(guide).toHaveTextContent('data/whatsapp');
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Save WhatsApp settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/bot/channels/whatsapp',expect.objectContaining({url:'http://evolution-api:8080'})));
});
it('requires a replacement instance key when an enabled WhatsApp connection changes hosting',async()=>{
    render(<NativeChannelSettings channel="whatsapp" status={{...base,enabled:true,mode:'WHATSAPP-BAILEYS',
        risk_acknowledged:true,url:'https://evolution.invalid',api_key_set:true,instance:'fixture',sending_number:'12025550123'}} refresh={vi.fn()}/>);
    fireEvent.change(screen.getByLabelText('Evolution hosting'),{target:{value:'local'}});
    fireEvent.click(screen.getByRole('checkbox',{name:/Acknowledge/}));
    expect(screen.getByRole('button',{name:'Save WhatsApp settings'})).toBeDisabled();
    expect(screen.getByText(/enter the key for the new/i)).toBeVisible();
    fireEvent.change(screen.getByLabelText('Evolution API key'),{target:{value:'replacement-fixture'}});
    expect(screen.getByRole('button',{name:'Save WhatsApp settings'})).toBeEnabled();
});
it.each([
    ['slack',undefined,'Connect a Slack workspace','Bot User OAuth Token'],
    ['whatsapp','WHATSAPP-BAILEYS','Pair a dedicated WhatsApp number','Link a device'],
    ['whatsapp','WHATSAPP-BUSINESS','Connect WhatsApp Cloud through Evolution','Verify and save'],
    ['whatsapp','WHATSAPP-BUSINESS','Choose a Cloud notification template','WhatsApp Manager'],
] as const)('renders numbered official steps next to each native configuration (%s, %s, %s)',(channel,mode,title,control)=>{
    render(<NativeChannelSettings channel={channel} status={{...base,mode}} refresh={vi.fn()}/>);
    const guide=screen.getByText(title,{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(5);
    expect(guide).toHaveTextContent(control);
    expect(guide).toHaveTextContent(/if it doesn.t work/i);
    expect(guide.querySelector('a[href^="https://"]')).toBeTruthy();
});

it('offers keyboard help for channel credentials without changing the enable control or saving',async()=>{
    render(<NativeChannelSettings channel="slack" status={{...base,app_token_set:true,bot_token_set:true}} refresh={vi.fn()}/>);
    const enable=screen.getByRole('checkbox',{name:'Enable Slack'});
    fireEvent.focus(screen.getByRole('button',{name:'Help for Enable Slack'}));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('saved Slack connection');
    fireEvent.click(screen.getByRole('button',{name:'Help for Enable Slack'}));
    expect(enable).not.toBeChecked();expect(axios.put).not.toHaveBeenCalled();
    fireEvent.blur(screen.getByRole('button',{name:'Help for Enable Slack'}));
    fireEvent.focus(screen.getByRole('button',{name:'Help for App-level token'}));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Saved privately');
    expect(screen.getByRole('button',{name:'Replace App-level token'})).toBeVisible();
    expect(axios.put).not.toHaveBeenCalled();
});
it('saves the own-number choice for a linked-device WhatsApp number',async()=>{
    vi.mocked(axios.put).mockResolvedValue({});
    render(<NativeChannelSettings channel="whatsapp" status={{...base,mode:'WHATSAPP-BAILEYS',api_key_set:true,risk_acknowledged:true,self_mode:false,
        url:'https://evolution.invalid',instance:'fixture',sending_number:'15550100'}} refresh={vi.fn()}/>);
    fireEvent.click(screen.getByRole('checkbox',{name:'Use your own number'}));
    fireEvent.click(screen.getByRole('button',{name:'Save WhatsApp settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/bot/channels/whatsapp',expect.objectContaining({self_mode:true,mode:'WHATSAPP-BAILEYS'})));
});
it('omits the own-number field for a server that does not report it',async()=>{
    vi.mocked(axios.put).mockResolvedValue({});
    render(<NativeChannelSettings channel="whatsapp" status={{...base,mode:'WHATSAPP-BAILEYS',api_key_set:true,risk_acknowledged:true,
        url:'https://evolution.invalid',instance:'fixture',sending_number:'15550100'}} refresh={vi.fn()}/>);
    fireEvent.click(screen.getByRole('button',{name:'Save WhatsApp settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalled());
    expect(vi.mocked(axios.put).mock.calls[0][1]).not.toHaveProperty('self_mode');
});

it.each([
    ['slack', {}, true],
    ['slack', {app_token_set: true, bot_token_set: true, enabled: true, installation_epoch: 2}, false],
    ['whatsapp', {}, true],
    ['whatsapp', {api_key_set: true, sending_number: '15550100', enabled: true}, false],
] as const)('opens the %s setup guide only while nothing is configured %#', (channel, change, open) => {
    const status = {generation: 1, enabled: false, installation_epoch: null, channel_state: 'disabled', proactive: false, template_verified: false, ...change};
    render(<NativeChannelSettings channel={channel} status={status} refresh={() => undefined}/>);
    const guide = screen.getByText(channel === 'slack' ? 'Connect a Slack workspace' : 'Pair a dedicated WhatsApp number', {selector: 'summary'}).closest('details')!;
    if (open) expect(guide).toHaveAttribute('open'); else expect(guide).not.toHaveAttribute('open');
});
