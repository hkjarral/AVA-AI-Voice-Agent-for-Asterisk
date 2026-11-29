// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {MemoryRouter} from 'react-router-dom';
import {axe} from 'vitest-axe';
import {beforeEach, describe, expect, it, vi} from 'vitest';
import type {RuntimeCall} from '../../utils/topologyModel';
import type {LiveTranscriptData, LiveTranscriptMessage} from '../../api/liveTranscript';
import type {LiveTranscriptResult} from '../../hooks/useLiveTranscript';
import {TranscriptDrawer} from './TranscriptDrawer';

const hook = vi.hoisted(() => ({useLiveTranscript: vi.fn()}));
vi.mock('../../hooks/useLiveTranscript', () => hook);
const reference = '0123456789abcdef';
const otherReference = 'fedcba9876543210';
const route: RuntimeCall['effective_route'] = {kind:'provider', provider_instance:'demo',provider_kind:'demo',pipeline_name:null,components:{},mode:'full_agent'};
const calls: RuntimeCall[] = [reference,otherReference].map((ref,index) => ({reference:ref,agent_slug:'demo',effective_route:route,routing_method:null,started_at:new Date(Date.now()-(index+3)*60000).toISOString(),observed_at:new Date().toISOString(),status:'active',conversation_state:'listening'}));
const message = (id:number, text=`Fictional utterance ${id}`): LiveTranscriptMessage => ({id,seq:id,rev:1,role:id%2?'caller':'ava',text,at:'2026-11-28T14:02:00Z',final:true,corrected:false,interrupted:false});
const data = (overrides:Partial<LiveTranscriptData> = {}): LiveTranscriptData => ({reference,state:'live',agent_slug:'demo',effective_route:route,started_at:calls[0].started_at!,observed_at:calls[0].observed_at,capability:'finals',history_stored:true,history_record_id:null,cursor:1,reset:false,truncated:false,messages:[],...overrides});
let result: LiveTranscriptResult;
const onClose = vi.fn();
const onSelectCall = vi.fn();
const view = (ref=reference) => <MemoryRouter><TranscriptDrawer reference={ref} agentName="Demo agent" routeLabel="Demo route" calls={calls} onSelectCall={onSelectCall} onClose={onClose}/></MemoryRouter>;
beforeEach(() => {
    vi.clearAllMocks();
    result={state:'live',messages:[message(1)],data:data(),lastSuccessAt:Date.now()};
    hook.useLiveTranscript.mockImplementation(() => result);
    Object.defineProperty(HTMLElement.prototype,'scrollTo',{configurable:true,value:vi.fn(function(this:HTMLElement, options:ScrollToOptions){this.scrollTop=options.top ?? 0;})});
});
describe('TranscriptDrawer', () => {
    it('opens a nonmodal dialog, labels the selected call without identity, and focuses Close', () => {
        render(view());
        expect(screen.getByRole('dialog',{name:'Live transcript'})).not.toHaveAttribute('aria-modal','true');
        expect(screen.getByRole('button',{name:'Close live transcript'})).toHaveFocus();
        expect(screen.getByText('Demo agent')).toBeVisible();
        expect(screen.getByText('Demo route')).toBeVisible();
        expect(screen.getByLabelText('Call')).toHaveValue(reference);
        expect(screen.getByLabelText('Selected call')).toHaveTextContent(/Started \d\d:\d\d · 3 min/);
        expect(hook.useLiveTranscript).toHaveBeenCalledWith(reference);
    });
    it.each([
        ['waiting','Waiting for the first utterance'],
        ['stale','Connection lost · retrying'],
        ['ended','Call ended'],
        ['expired','This call is no longer available'],
        ['unavailable','Live transcript unavailable right now'],
        ['no-access','You do not have access to live transcripts'],
    ] as const)('shows %s copy', (state,copy) => {
        result={...result,state,messages:[]};
        render(view());
        expect(screen.getByText(copy)).toBeVisible();
    });
    it('does not add a live banner and renders message roles, local time, and tags', () => {
        result.messages=[message(1),{...message(2),corrected:true,interrupted:true}];
        render(view());
        expect(screen.queryByRole('status')).not.toBeInTheDocument();
        expect(screen.getByText('Caller')).toBeVisible();
        expect(screen.getByText('AVA')).toBeVisible();
        expect(screen.getByText('interrupted')).toBeVisible();
        expect(screen.getByText('edited')).toBeVisible();
        expect(screen.getAllByRole('listitem')[0].querySelector('time')).toHaveTextContent(/\d\d:\d\d/);
    });
    it.each([
        ['finals_lagged','Caller text may appear after the reply completes (provider limitation)'],
        ['finals_no_corrections','Interrupted replies are marked, not corrected'],
        ['none','Live transcript is not available for this provider'],
    ] as const)('explains %s capability', (capability,copy) => {
        result.data=data({capability});
        render(view());
        expect(screen.getByText(copy)).toBeVisible();
        if(capability==='none') expect(screen.queryByText('Fictional utterance 1')).not.toBeInTheDocument();
    });
    it('explains when history is off, and only links an actual ended history record', () => {
        result.data=data({history_stored:false});
        const {rerender}=render(view());
        expect(screen.getByText('Call history is off · this transcript is not stored')).toBeVisible();
        expect(screen.queryByRole('link')).not.toBeInTheDocument();
        result={...result,state:'ended',data:data({state:'ended',history_record_id:'fictional record/with space'})};
        rerender(view());
        expect(screen.getByRole('link',{name:'Open in Call history'})).toHaveAttribute('href','/history?id=fictional%20record%2Fwith%20space');
        result.data=data({state:'ended'});
        rerender(view());
        expect(screen.queryByRole('link')).not.toBeInTheDocument();
    });
    it('explains a truncated transcript without exposing text after access loss or for an unsupported provider', () => {
        const {rerender}=render(view());
        expect(screen.queryByText('Earlier messages are not available')).not.toBeInTheDocument();
        result.data=data({truncated:true});
        rerender(view());
        expect(screen.getByText('Earlier messages are not available')).toBeVisible();
        result.data=data({truncated:true,capability:'none'});
        rerender(view());
        expect(screen.getByText('Live transcript is not available for this provider')).toBeVisible();
        expect(screen.queryByText('Fictional utterance 1')).not.toBeInTheDocument();
        result.state='no-access';
        rerender(view());
        expect(screen.queryByText('Earlier messages are not available')).not.toBeInTheDocument();
        expect(screen.queryByText('Fictional utterance 1')).not.toBeInTheDocument();
    });
    it('renders malicious and markdown-looking message content as plain text', () => {
        const text='<img src=x onerror=alert(1)> **hello** [open](https://example.invalid)';
        result.messages=[message(1,text)];
        const {container}=render(view());
        expect(screen.getByText(text)).toBeVisible();
        expect(container.querySelector('img')).toBeNull();
        expect(screen.queryByRole('link')).toBeNull();
    });
    it('counts new IDs while paused, ignores corrections, and catches up', () => {
        const {rerender}=render(view());
        const list=screen.getByRole('list',{name:'Transcript messages'});
        expect(list).toHaveAttribute('aria-live','polite');
        fireEvent.click(screen.getByRole('checkbox',{name:'Auto-scroll'}));
        expect(list).toHaveAttribute('aria-live','off');
        list.scrollTop=42;
        fireEvent.scroll(list);
        result.messages=[{...message(1,'Corrected fictional text'),rev:2,corrected:true,seq:2}];
        rerender(view());
        expect(screen.queryByRole('button',{name:/new/})).not.toBeInTheDocument();
        result.messages=[...result.messages,message(2),message(3)];
        rerender(view());
        expect(screen.getByRole('button',{name:'2 new'})).toBeVisible();
        expect(list.scrollTop).toBe(42);
        fireEvent.click(screen.getByRole('button',{name:'2 new'}));
        expect(screen.queryByRole('button',{name:'2 new'})).not.toBeInTheDocument();
        expect(screen.getByRole('checkbox',{name:'Auto-scroll'})).toBeChecked();
        expect(list.scrollTo).toHaveBeenCalled();
    });
    it('follows new messages by default and resets counters and toggles on call switch', () => {
        const {rerender}=render(view());
        const list=screen.getByRole('list',{name:'Transcript messages'});
        vi.mocked(list.scrollTo).mockClear();
        result.messages=[message(1),message(2)];
        rerender(view());
        expect(list.scrollTo).toHaveBeenCalled();
        fireEvent.click(screen.getByRole('checkbox',{name:'Auto-scroll'}));
        result.messages=[...result.messages,message(3)];
        rerender(view());
        expect(screen.getByRole('button',{name:'1 new'})).toBeVisible();
        fireEvent.change(screen.getByLabelText('Call'),{target:{value:otherReference}});
        expect(onSelectCall).toHaveBeenCalledWith(otherReference);
        result={...result,messages:[],data:null,state:'waiting'};
        rerender(view(otherReference));
        expect(hook.useLiveTranscript).toHaveBeenLastCalledWith(otherReference);
        expect(screen.queryByText('Fictional utterance 1')).not.toBeInTheDocument();
        expect(screen.queryByRole('button',{name:'1 new'})).not.toBeInTheDocument();
        expect(screen.getByRole('checkbox',{name:'Auto-scroll'})).toBeChecked();
    });
    it('keeps call selection, transcript scrolling, and Auto-scroll reachable by keyboard', async () => {
        const user=userEvent.setup();
        render(view());
        await user.tab();
        expect(screen.getByRole('combobox',{name:'Call'})).toHaveFocus();
        await user.selectOptions(screen.getByRole('combobox',{name:'Call'}),otherReference);
        expect(onSelectCall).toHaveBeenCalledWith(otherReference);
        await user.tab();
        expect(screen.getByRole('list',{name:'Transcript messages'})).toHaveFocus();
        await user.tab();
        const auto=screen.getByRole('checkbox',{name:'Auto-scroll'});
        expect(auto).toHaveFocus();
        await user.keyboard(' ');
        expect(auto).not.toBeChecked();
        await user.keyboard(' ');
        expect(auto).toBeChecked();
    });
    it('closes on the close button and Escape within the drawer, while retaining normal Tab navigation', () => {
        render(view());
        fireEvent.keyDown(screen.getByRole('button',{name:'Close live transcript'}),{key:'Escape'});
        expect(onClose).toHaveBeenCalledTimes(1);
        fireEvent.click(screen.getByRole('button',{name:'Close live transcript'}));
        expect(onClose).toHaveBeenCalledTimes(2);
        fireEvent.keyDown(document.body,{key:'Escape'});
        expect(onClose).toHaveBeenCalledTimes(2);
    });
    it('never displays retained text after access loss, writes no storage, and has no axe violations', async () => {
        const storage=vi.spyOn(Storage.prototype,'setItem');
        result.state='no-access';
        const {container}=render(view());
        expect(screen.queryByText('Fictional utterance 1')).not.toBeInTheDocument();
        expect(storage).not.toHaveBeenCalled();
        // jsdom has no layout or canvas; contrast is checked in browser evidence.
        expect((await axe(container,{rules:{'color-contrast':{enabled:false}}})).violations).toEqual([]);
        storage.mockRestore();
    });
    it('preserves the visible message anchor when corrected text above grows', () => {
        result.messages=[message(1),message(2)];
        const {rerender}=render(view());
        const list=screen.getByRole('list',{name:'Transcript messages'});
        const entries=screen.getAllByRole('listitem');
        let shifted=false;
        const rect=(top:number,bottom:number) => ({top,bottom,left:0,right:400,width:400,height:bottom-top,x:0,y:top,toJSON(){return {};}});
        vi.spyOn(list,'getBoundingClientRect').mockImplementation(()=>rect(100,400));
        vi.spyOn(entries[0],'getBoundingClientRect').mockImplementation(()=>rect(0,90));
        vi.spyOn(entries[1],'getBoundingClientRect').mockImplementation(()=>rect(shifted?160:110,shifted?220:170));
        list.scrollTop=60;
        fireEvent.scroll(list);
        fireEvent.click(screen.getByRole('checkbox',{name:'Auto-scroll'}));
        shifted=true;
        result.messages=[{...message(1,'Longer corrected fictional text'),corrected:true,rev:2,seq:3},message(2)];
        rerender(view());
        expect(list.scrollTop).toBe(110);
    });
    it('has no structural axe violations with live messages and all controls', async () => {
        const {container}=render(view());
        expect((await axe(container,{rules:{'color-contrast':{enabled:false}}})).violations).toEqual([]);
    });
    it('clears paused view state when unmounted and reopened', () => {
        const first=render(view());
        fireEvent.click(screen.getByRole('checkbox',{name:'Auto-scroll'}));
        first.unmount();
        render(view());
        expect(within(screen.getByRole('dialog')).getByRole('checkbox',{name:'Auto-scroll'})).toBeChecked();
    });
});
