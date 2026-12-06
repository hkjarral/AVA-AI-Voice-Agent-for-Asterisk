// @vitest-environment jsdom
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import axios from 'axios';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { CallRecordingPage } from './CallRecordingPage';
import LoginPage from './LoginPage';

const state = vi.hoisted(()=>({ user:{username:'fixture',is_recovery:false},capabilities:['calls.content'],login:vi.fn() }));
vi.mock('../auth/AuthContext',()=>({useAuth:()=>state}));
const ticket='A'.repeat(43);
function open() {
    return render(<MemoryRouter initialEntries={['/call-recording#'+ticket]}><CallRecordingPage/></MemoryRouter>);
}
beforeEach(()=>{
    vi.restoreAllMocks();
    state.capabilities=['calls.content'];
    URL.createObjectURL=vi.fn(()=> 'blob:private-fixture');
    URL.revokeObjectURL=vi.fn();
});
describe('signed-in recording',()=>{
    it('uses authenticated axios, renders an audio player and revokes its local URL',async()=>{
        const get=vi.spyOn(axios,'get').mockResolvedValue({data:new Blob(['wave'],{type:'audio/wav'})});
        const view=open();
        expect((await screen.findByLabelText('Call recording')).getAttribute('src')).toBe('blob:private-fixture');
        expect(get).toHaveBeenCalledWith('/api/call-feed/recordings/'+ticket,expect.objectContaining({responseType:'blob'}));
        view.unmount(); expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:private-fixture');
    });
    it('keeps content private after denial and explains an expired link',async()=>{
        vi.spyOn(axios,'get').mockRejectedValue(new Error('private-server-detail'));
        open(); expect((await screen.findByRole('alert')).textContent).toMatch(/ask.*listen/i);
        expect(screen.queryByText('private-server-detail')).toBeNull();
    });
    it('requires a content grant before loading',()=>{
        state.capabilities=[];const get=vi.spyOn(axios,'get');open(); expect(get).not.toHaveBeenCalled();
        expect(screen.getByRole('alert').textContent).toMatch(/call content/i);
    });
    it('preserves the exact recording fragment through sign-in',async()=>{
        vi.spyOn(axios,'get').mockResolvedValue({data:new Blob(['wave'],{type:'audio/wav'})});
        render(<MemoryRouter initialEntries={[{pathname:'/login',state:{from:{pathname:'/call-recording',hash:'#'+ticket}}}]}><Routes>
            <Route path="/login" element={<LoginPage/>}/><Route path="/call-recording" element={<CallRecordingPage/>}/>
        </Routes></MemoryRouter>);
        fireEvent.change(screen.getByLabelText('Username'),{target:{value:'fixture'}});
        fireEvent.change(screen.getByLabelText('Password'),{target:{value:'fixture'}});
        fireEvent.click(screen.getByRole('button',{name:'Sign in'}));
        await waitFor(()=>expect(screen.getByLabelText('Call recording')).toBeTruthy());
    });
});
describe('page header',()=>{
    it('uses the shared page header with a readiness line and keeps the Call History link',async()=>{
        vi.spyOn(axios,'get').mockResolvedValue({data:new Blob(['wave'],{type:'audio/wav'})});
        open();
        expect(screen.getByRole('heading',{level:1,name:'Call recording'})).toBeTruthy();
        await screen.findByLabelText('Call recording');
        expect(document.querySelector('[data-readiness]')?.textContent).toContain('Recording ready');
        expect(screen.getByRole('link',{name:'Open Call History'}).getAttribute('href')).toBe('/history');
        expect(document.querySelector('main')?.className).not.toMatch(/mx-auto|max-w-/);
    });
});
