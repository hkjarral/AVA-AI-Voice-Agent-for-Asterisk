// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {RecentCallsCard} from './RecentCallsCard';
import {QueryContext,QueryStore} from '../../lib/query';
vi.mock('axios');
const row={record_id:'synthetic-recording',start_time:'2026-01-01T00:00:00Z',duration_seconds:62,outcome:'completed',caller_label:'15555550123',agent_slug:'desk',agent_name:'Desk',agent_join_state:'matched' as const};
const page=(canContent=true)=>render(<MemoryRouter><QueryContext.Provider value={new QueryStore()}><RecentCallsCard calls={[row]} total={42} observedAt={new Date().toISOString()} canContent={canContent}/></QueryContext.Provider></MemoryRouter>);
beforeEach(()=>{vi.resetAllMocks();vi.mocked(axios.get).mockResolvedValue({data:{has_recording:true,filename:'synthetic.wav',file_size_bytes:100,duration_hint:'available'}});});
it('shows Audio only after a positive authorized metadata check and uses the existing authenticated player',async()=>{
 page();expect(screen.queryByRole('button',{name:'Audio'})).toBeNull();fireEvent.click(await screen.findByRole('button',{name:'Audio'}));expect(await screen.findByRole('button',{name:'Play recording'})).toBeVisible();
 expect(vi.mocked(axios.get).mock.calls.every(([url])=>String(url).endsWith('/recording'))).toBe(true);expect(screen.getByText(/Showing 1 of 42 recorded calls · Last 24 hours · UTC/)).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:'Close recording'}));expect(screen.queryByRole('button',{name:'Play recording'})).toBeNull();
});
it('never probes or offers audio without the content grant',()=>{page(false);expect(axios.get).not.toHaveBeenCalled();expect(screen.queryByRole('button',{name:'Audio'})).toBeNull();});
it.each([false,'rejected','empty'])('keeps recent calls usable when recording is %s',async state=>{
 if(state==='rejected')vi.mocked(axios.get).mockRejectedValue(Error('PRIVATE'));
 else vi.mocked(axios.get).mockResolvedValue({data:{has_recording:state!==false,duration_hint:state==='empty'?'empty':null}});
 page();await waitFor(()=>expect(axios.get).toHaveBeenCalledOnce());expect(screen.getByText('15555550123')).toBeVisible();expect(screen.queryByRole('button',{name:'Audio'})).toBeNull();expect(screen.queryByText('PRIVATE')).toBeNull();
});
