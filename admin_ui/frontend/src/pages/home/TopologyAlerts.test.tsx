// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {TopologyAlerts} from './TopologyAlerts';
import {QueryContext,QueryStore} from '../../lib/query';
vi.mock('axios');
const auth=vi.hoisted(()=>({isAdmin:true,capabilities:['config.read']}));
vi.mock('../../auth/AuthContext',()=>({useAuth:()=>auth}));
const alert={id:'synthetic',kind:'service_restarted',state:'open',subject:'admin',summary:'Service restarted',detail:'Info',severity:'info',href:'/docker',last_seen:'2026-01-01T00:00:00Z'};
let rows:any[];
const page=()=>render(<MemoryRouter><QueryContext.Provider value={new QueryStore()}><TopologyAlerts/></QueryContext.Provider></MemoryRouter>);
beforeEach(()=>{vi.resetAllMocks();auth.isAdmin=true;auth.capabilities=['config.read'];rows=[alert];vi.mocked(axios.get).mockImplementation(async()=>({data:{alerts:rows}}));});
it('retains info alerts and administrator acknowledgement on Topology, refreshing after completion',async()=>{
 vi.mocked(axios.post).mockImplementation(async()=>{rows=[{...alert,state:'acknowledged'}];return {data:{}};});
 page();fireEvent.click(await screen.findByRole('button',{name:'Acknowledge'}));
 await waitFor(()=>expect(screen.getByText('acknowledged')).toBeVisible());
 expect(axios.post).toHaveBeenCalledWith('/api/alerts/synthetic/acknowledge');expect(screen.queryByRole('button',{name:'Acknowledge'})).toBeNull();
});
it('keeps acknowledgement admin-only and suppresses reads without config access',async()=>{
 auth.isAdmin=false;const view=page();await screen.findByText('Service restarted');expect(screen.queryByRole('button',{name:'Acknowledge'})).toBeNull();view.unmount();vi.mocked(axios.get).mockClear();auth.capabilities=[];page();expect(axios.get).not.toHaveBeenCalled();
});
it('prevents duplicate acknowledgements and reports failure without losing the alert',async()=>{
 let fail!:(error:Error)=>void;vi.mocked(axios.post).mockImplementation(()=>new Promise((_ok,reject)=>{fail=reject;}));
 page();fireEvent.click(await screen.findByRole('button',{name:'Acknowledge'}));expect(screen.getByRole('button',{name:'Acknowledge'})).toBeDisabled();fireEvent.click(screen.getByRole('button',{name:'Acknowledge'}));expect(axios.post).toHaveBeenCalledOnce();await act(async()=>fail(Error('PRIVATE')));expect(screen.getByText('Could not acknowledge this alert.')).toBeVisible();expect(screen.queryByText('PRIVATE')).toBeNull();expect(screen.getByRole('button',{name:'Acknowledge'})).toBeEnabled();
});
