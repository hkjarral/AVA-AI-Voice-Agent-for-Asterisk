// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { CompatibilityPage, LegacySettingsRedirect, SetupEntry } from './CompatibilityPage';
vi.mock('../../pages/System/ModelsPage',()=>({default:()=> <button>Models runtime tab</button>}));
vi.mock('../../pages/Advanced/BargeInPage',()=>({default:()=> <button>Original barge-in control</button>}));
vi.mock('../../pages/MCPPage',()=>({default:()=> <button>Original MCP control</button>}));
function Location(){const location=useLocation();return <output aria-label="Current settings URL">{location.pathname+location.search+location.hash}</output>;}
for(const [old,to,page,label] of [
 ['/llm','/models#runtime','models','Models runtime tab'],
 ['/barge-in','/vad#barge-in','vad','Original barge-in control'],
 ['/mcp','/tools?tab=mcp','tools','Original MCP control'],
] as const)it(`keeps ${old} controls reachable through its redirect`,async()=>{
 render(<MemoryRouter initialEntries={[old]}><Location/><Routes><Route path={old} element={<LegacySettingsRedirect to={to}/>}/><Route path={`/${page}`} element={<CompatibilityPage page={page}/>}/></Routes></MemoryRouter>);
 expect(await screen.findByRole('button',{name:label})).toBeVisible();
 expect(screen.getByLabelText('Current settings URL')).toHaveTextContent(to);
});
it('keeps both setup and existing Asterisk checks reachable',()=>{
 render(<MemoryRouter><SetupEntry/></MemoryRouter>);
 expect(screen.getByRole('link',{name:'Run setup wizard'})).toHaveAttribute('href','/wizard');
 expect(screen.getByRole('link',{name:'Asterisk connection checks'})).toHaveAttribute('href','/asterisk');
});

it.each(['/models#runtime','/models?tab=runtime'])('hosts the accepted Models runtime through %s',async path=>{render(<MemoryRouter initialEntries={[path]}><CompatibilityPage page="models"/></MemoryRouter>);expect(await screen.findByRole('button',{name:'Models runtime tab'})).toBeVisible();expect(screen.queryByRole('navigation',{name:'Settings views'})).toBeNull();});
