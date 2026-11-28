// @vitest-environment jsdom
/// <reference types="vite/client" />
import { createElement, Fragment } from 'react';
import { render, screen } from '@testing-library/react';
import { beforeAll, expect, it, vi } from 'vitest';
import { MemoryRouter, useLocation } from 'react-router-dom';
import legacyRoutes from './routes.7x.json';

vi.mock('axios', () => ({ default: { get: vi.fn(async () => ({data:{configured:true}})) } }));
vi.mock('./auth/AuthContext', async importActual => ({
    ...await importActual<typeof import('./auth/AuthContext')>(),
    useAuth: () => ({user:{username:'fixture',role:'admin'},isAdmin:true,isAuthenticated:true,token:'fixture',capabilities:['calls.read','config.read']}),
}));
vi.mock('./components/layout/AppShell', () => ({ default: ({children}: {children:React.ReactNode})=>children }));

// Mount the production route tree. Stub leaf data views so each assertion can
// identify the page React actually selected, without unrelated API requests.
const views = Object.keys(import.meta.glob('./pages/**/*.tsx')).filter(path=>!path.includes('.test.'));
let ApplicationRoutes: typeof import('./App')['ApplicationRoutes'];
beforeAll(async()=>{
    for (const page of new Set(Object.values(legacyRoutes))) {
        if (page==='LegacyContextsRedirect') continue;
        if (page==='AsteriskPage') {vi.doMock('./pages/SetupPage',()=>({default:()=>createElement('output',null,'Mounted SetupPage')}));continue;}
        const path=views.find(view=>view.endsWith('/'+page+'.tsx'));
        if (!path) throw new Error('Missing baseline view '+page);
        vi.doMock(path,()=>({default:()=>createElement('output',null,'Mounted '+page)}));
    }
    ({ApplicationRoutes}=await import('./App'));
});
function RedirectLocation(){const location=useLocation();return createElement('output',{'aria-label':'Current route'},location.pathname+location.search+location.hash);}
it.each(Object.entries(legacyRoutes))('preserves the 7.x deep link %s',async(pattern,page)=>{
    const view=['/mcp','/barge-in','/asterisk'].includes(pattern)?createElement(Fragment,null,createElement(RedirectLocation),createElement(ApplicationRoutes)):createElement(ApplicationRoutes);
    render(createElement(MemoryRouter,{initialEntries:[pattern.replace(':slug','fixture-agent')]},view));
    if (page==='LegacyContextsRedirect') expect(await screen.findByRole('heading',{name:'Contexts were replaced by Agents'})).toBeTruthy();
    else if(pattern==='/asterisk'){expect(await screen.findByText('Mounted SetupPage')).toBeTruthy();expect(screen.getByLabelText('Current route').textContent).toBe('/setup');}
    else if(pattern==='/mcp'){expect(await screen.findByText('Mounted ToolsPage')).toBeTruthy();expect(screen.getByLabelText('Current route').textContent).toBe('/tools?tab=mcp');}
    else if(pattern==='/barge-in'){expect(await screen.findByText('Mounted VADPage')).toBeTruthy();expect(screen.getByLabelText('Current route').textContent).toBe('/vad#barge-in');}
    else expect(await screen.findByText('Mounted '+page)).toBeTruthy();
});
