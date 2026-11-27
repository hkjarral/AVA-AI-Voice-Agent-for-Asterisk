// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {AvaBotSummary} from './AvaBotSummary';
import {QueryContext,QueryStore} from '../../lib/query';
const auth=vi.hoisted(()=>({isAdmin:true,capabilities:['config.approve'],user:{is_recovery:false}}));
vi.mock('../../auth/AuthContext',()=>({useAuth:()=>auth}));vi.mock('axios');
const page=()=>render(<QueryContext.Provider value={new QueryStore()}><MemoryRouter><AvaBotSummary/></MemoryRouter></QueryContext.Provider>);
beforeEach(()=>{vi.resetAllMocks();auth.isAdmin=true;auth.user.is_recovery=false;auth.capabilities=['config.approve'];});
it('keeps offline and license unavailable honest without an invented pending count',async()=>{vi.mocked(axios.get).mockResolvedValue({data:{enabled:true,channel_state:'offline',license_state:null}});page();expect(await screen.findByText('offline')).toBeVisible();expect(screen.getByText('License: Unavailable')).toBeVisible();expect(screen.queryByText(/Pending approvals/)).toBeNull();expect(screen.getByRole('link',{name:'Review channels and requests'})).toHaveAttribute('href','/ava-bot');});
it('does not request own-session bot state for a recovery account',()=>{auth.user.is_recovery=true;page();expect(axios.get).not.toHaveBeenCalled();expect(screen.getByText(/authorized named session/)).toBeVisible();});
it('distinguishes a forbidden request from a measured offline service',async()=>{vi.mocked(axios.get).mockRejectedValue({response:{status:403}});page();expect(await screen.findByText('Bot status forbidden for this account')).toBeVisible();expect(screen.queryByText('offline')).toBeNull();});
it('does not offer the administrator page to a non-admin config approver',()=>{auth.isAdmin=false;page();expect(axios.get).not.toHaveBeenCalled();expect(screen.queryByRole('link',{name:'Review channels and requests'})).toBeNull();});
