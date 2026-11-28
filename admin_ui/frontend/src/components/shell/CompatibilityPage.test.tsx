// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { CompatibilityPage, LegacySettingsRedirect, SetupEntry } from './CompatibilityPage';
vi.mock('../../pages/Advanced/LLMPage',()=>({default:()=> <button>Original LLM control</button>}));
vi.mock('../../pages/Advanced/BargeInPage',()=>({default:()=> <button>Original barge-in control</button>}));
vi.mock('../../pages/MCPPage',()=>({default:()=> <button>Original MCP control</button>}));
for(const [old,to,page,label] of [
 ['/llm','/models#runtime','models','Original LLM control'],
 ['/barge-in','/vad#barge-in','vad','Original barge-in control'],
 ['/mcp','/tools?tab=mcp','tools','Original MCP control'],
] as const)it(`keeps ${old} controls reachable through its redirect`,async()=>{
 render(<MemoryRouter initialEntries={[old]}><Routes><Route path={old} element={<LegacySettingsRedirect to={to}/>}/><Route path={`/${page}`} element={<CompatibilityPage page={page}/>}/></Routes></MemoryRouter>);
 expect(await screen.findByRole('button',{name:label})).toBeVisible();
});
it('keeps both setup and existing Asterisk checks reachable',()=>{
 render(<MemoryRouter><SetupEntry/></MemoryRouter>);
 expect(screen.getByRole('link',{name:'Run setup wizard'})).toHaveAttribute('href','/wizard');
 expect(screen.getByRole('link',{name:'Asterisk connection checks'})).toHaveAttribute('href','/asterisk');
});
