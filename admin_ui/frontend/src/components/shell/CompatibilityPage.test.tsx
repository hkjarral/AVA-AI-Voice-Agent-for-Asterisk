// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { CompatibilityPage } from './CompatibilityPage';
import { ApplicationRoutes } from '../../App';
const delayed=vi.hoisted(()=>({ready:undefined as (()=>void)|undefined}));
vi.mock('../../pages/Advanced/VADPage',async()=>{await new Promise<void>(resolve=>{delayed.ready=resolve;});return {default:()=> <section id="barge-in">Mounted barge-in section</section>};});
vi.mock('../../pages/System/ModelsPage',()=>({default:()=> <button>Models runtime tab</button>}));
vi.mock('axios',()=>({default:{get:vi.fn(async()=>({data:{configured:true}}))}}));
vi.mock('../../auth/AuthContext',async importActual=>({...await importActual<typeof import('../../auth/AuthContext')>(),useAuth:()=>({user:{username:'fixture',role:'admin'},isAdmin:true,isAuthenticated:true,token:'fixture',capabilities:['config.read']})}));
vi.mock('../layout/AppShell',()=>({default:({children}:{children:React.ReactNode})=>children}));
function Location(){const location=useLocation();return <output aria-label="Current settings URL">{location.pathname+location.search+location.hash}</output>;}
it('routes the legacy LLM link through the actual App runtime destination',async()=>{
 render(<MemoryRouter initialEntries={['/llm']}><Location/><ApplicationRoutes/></MemoryRouter>);
 expect(await screen.findByRole('button',{name:'Models runtime tab'})).toBeVisible();
 expect(screen.getByLabelText('Current settings URL')).toHaveTextContent('/models?tab=runtime');
 expect(screen.queryByRole('navigation',{name:'Settings views'})).toBeNull();
});
it.each(['/models#runtime','/models?tab=runtime'])('hosts the accepted Models runtime through %s',async path=>{render(<MemoryRouter initialEntries={[path]}><CompatibilityPage page="models"/></MemoryRouter>);expect(await screen.findByRole('button',{name:'Models runtime tab'})).toBeVisible();expect(screen.queryByRole('navigation',{name:'Settings views'})).toBeNull();});

it('follows the actual barge-in alias only after App commits the lazy VAD target',async()=>{
 const original=Object.getOwnPropertyDescriptor(HTMLElement.prototype,'scrollIntoView');const scroll=vi.fn();
 Object.defineProperty(HTMLElement.prototype,'scrollIntoView',{value:scroll,configurable:true});
 try {
  render(<MemoryRouter initialEntries={['/barge-in?agent=desk']}><Location/><ApplicationRoutes/></MemoryRouter>);
  await waitFor(()=>expect(delayed.ready).toBeDefined());
  expect(scroll).not.toHaveBeenCalled();
  await act(async()=>{delayed.ready!();});
  expect(await screen.findByText('Mounted barge-in section')).toBeVisible();
  expect(screen.getByLabelText('Current settings URL')).toHaveTextContent('/vad?agent=desk#barge-in');
  expect(scroll).toHaveBeenCalledExactlyOnceWith({block:'start'});
  expect(scroll.mock.instances[0]).toBe(screen.getByText('Mounted barge-in section'));
 } finally {if(original)Object.defineProperty(HTMLElement.prototype,'scrollIntoView',original);else delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;}
});
