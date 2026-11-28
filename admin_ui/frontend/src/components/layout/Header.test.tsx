// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import Header from './Header';
vi.mock('axios',()=>({default:{get:vi.fn(async()=>({data:{items:[],unread:0}}))}}));
const auth=vi.hoisted(()=>({isAdmin:true,capabilities:['calls.read','config.read']}));
vi.mock('../../auth/AuthContext',()=>({useAuth:()=>auth}));
vi.mock('../../hooks/useTheme',()=>({useTheme:()=>({theme:'light',cycleTheme:vi.fn()})}));
beforeEach(()=>{vi.clearAllMocks();auth.capabilities=['calls.read','config.read'];});
afterEach(()=>{cleanup();vi.useRealTimers();});
it('places the monochrome notices bell before Ask AVA without replacing header actions',()=>{
 render(<MemoryRouter initialEntries={['/history']}><Header/></MemoryRouter>);
 const bell=screen.getByRole('button',{name:'Notifications'});
 expect(bell.compareDocumentPosition(screen.getByRole('button',{name:'Ask AVA'})) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
 expect(bell).toHaveAttribute('title',expect.stringContaining('Notifications'));
 expect(screen.getByRole('button',{name:/Current theme/})).toBeVisible();
 expect(screen.getByText('History')).toBeVisible();
});
it('does not mount or poll notices without config.read while preserving Ask AVA access',async()=>{
 vi.useFakeTimers();auth.capabilities=['calls.read'];
 render(<MemoryRouter><Header/></MemoryRouter>);
 await act(async()=>{vi.advanceTimersByTime(120000);});
 expect(screen.queryByRole('button',{name:'Notifications'})).toBeNull();
 expect(screen.getByRole('button',{name:'Ask AVA'})).toBeVisible();
 expect(axios.get).not.toHaveBeenCalled();
});
