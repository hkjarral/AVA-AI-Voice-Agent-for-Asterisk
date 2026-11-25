// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import axios from 'axios';
import {beforeEach, describe, expect, it, vi} from 'vitest';
import CallAvaPanel from './CallAvaPanel';

vi.mock('axios');
const original = {enabled:true,version:1,allowlist:['42'],pin:'385294',pin_set:true,engine:null,
    engine_options:[{kind:'pipeline',name:'desk'}],extension:null,locked_out:false};
let current = {...original};
beforeEach(()=>{
    vi.resetAllMocks();
    current = {...original};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/call-ava'?current:{status:'paired'}}));
});

describe('Call AVA settings',()=>{
    it('shows reachability, reveals a PIN on request and clears it after rotation',async()=>{
        render(<CallAvaPanel isAdmin/>);
        expect(await screen.findByText('Call AVA is on but unreachable.')).toBeVisible();
        expect(screen.queryByText(original.pin)).toBeNull();
        fireEvent.click(screen.getByRole('button',{name:'Show PIN'}));
        expect(screen.getByText(original.pin)).toBeVisible();
        vi.mocked(axios.post).mockImplementation(async ()=>{
            current={...current,pin:'607381',version:2};return {data:{version:2}};
        });
        fireEvent.click(screen.getByRole('button',{name:'Regenerate PIN'}));
        expect(axios.post).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button',{name:'Confirm regeneration'}));
        await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/call-ava/regenerate-pin',{expected_version:1}));
        await waitFor(()=>expect(screen.queryByText(original.pin)).toBeNull());
        expect(screen.queryByText(current.pin)).toBeNull();
    });

    it('preserves the draft on stale save and reloads the current version explicitly',async()=>{
        render(<CallAvaPanel isAdmin/>);
        const allowlist=await screen.findByLabelText('Allowed extensions');
        fireEvent.change(allowlist,{target:{value:'42, 77'}});
        fireEvent.change(screen.getByLabelText('Voice engine'),{target:{value:'pipeline:desk'}});
        vi.mocked(axios.put).mockRejectedValue({response:{status:409}});
        fireEvent.click(screen.getByRole('button',{name:'Save phone settings'}));
        await screen.findByText(/another operator/i);
        expect(allowlist).toHaveValue('42, 77');
        expect(axios.put).toHaveBeenCalledWith('/api/call-ava',{enabled:true,allowlist:['42','77'],
            engine:{kind:'pipeline',name:'desk'},expected_version:1});
        current={...current,version:2,allowlist:['55']};
        fireEvent.click(screen.getByRole('button',{name:'Load current settings'}));
        await waitFor(()=>expect(allowlist).toHaveValue('55'));
    });

    it('hides credentials and mutation controls for viewers even if a stale payload contains a PIN',async()=>{
        render(<CallAvaPanel isAdmin={false}/>);
        expect(await screen.findByText('PIN set')).toBeVisible();
        expect(screen.queryByText(original.pin)).toBeNull();
        expect(screen.queryByRole('button',{name:/PIN|save phone/i})).toBeNull();
    });
});

it('offers the consent-based extension setup to an administrator only',async()=>{
    const {rerender}=render(<CallAvaPanel isAdmin/>);
    const open=await screen.findByRole('button',{name:'Add an extension for Call AVA'});
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(open);
    await waitFor(()=>expect(vi.mocked(axios.get).mock.calls.some(([url])=>url==='/api/pbx/detect')).toBe(true));
    rerender(<CallAvaPanel isAdmin={false}/>);
    expect(screen.queryByRole('button',{name:'Add an extension for Call AVA'})).toBeNull();
});

it('shows spoofing guidance and clears only the selected lock for an administrator',async()=>{
    current={...original, extension_locks:[{id:'incident-fixture',extension:'711',expires_at:2000000000}]} as typeof original;
    const {rerender}=render(<CallAvaPanel isAdmin/>);
    expect(await screen.findByText(/spoofed caller ID/i)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Clear lock for 711'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/call-ava/locks/incident-fixture/clear'));
    rerender(<CallAvaPanel isAdmin={false}/>);
    expect(screen.queryByRole('button',{name:/clear lock/i})).toBeNull();
});
it('shows the numbered handset test, PIN privacy and normal verification in the Call AVA panel',async()=>{
    render(<CallAvaPanel isAdmin/>);
    const guide=(await screen.findByText('Set up and call AVA from a handset',{selector:'summary'})).closest('details')!;
    expect(guide.querySelectorAll('ol li').length).toBeGreaterThan(5);
    expect(guide).toHaveTextContent('Save phone settings');
    expect(guide).toHaveTextContent('pound key');
    expect(guide).not.toHaveTextContent(original.pin);
});
