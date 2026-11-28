import { Suspense, lazy } from 'react';
import { Link, Navigate, useLocation, useSearchParams } from 'react-router-dom';
const Models=lazy(()=>import('../../pages/System/ModelsPage'));
const VAD=lazy(()=>import('../../pages/Advanced/VADPage'));
const BargeIn=lazy(()=>import('../../pages/Advanced/BargeInPage'));
const Tools=lazy(()=>import('../../pages/ToolsPage'));
const MCP=lazy(()=>import('../../pages/MCPPage'));
export function LegacySettingsRedirect({to}: {to:string}) {return <Navigate to={to} replace/>;}
export function CompatibilityPage({page}: {page:'models'|'vad'|'tools'}) {
 const [params]=useSearchParams();const {hash}=useLocation();
 // Models owns its tabs; the local LLM settings live on its Runtime tab (`/llm` → `/models#runtime`).
 if(page==='models')return <Suspense fallback={<p role="status">Loading settings…</p>}><Models/></Suspense>;
 const panel=page==='vad'&&hash==='#barge-in'?'barge-in':page==='tools'&&params.get('tab')==='mcp'?'mcp':null;
 const body=panel==='barge-in'?<BargeIn/>:panel==='mcp'?<MCP/>:page==='vad'?<VAD/>:<Tools/>;
 const base=`/${page}`;
 return <div className="space-y-4"><nav aria-label="Settings views" className="flex flex-wrap gap-4 border-b pb-3 text-sm">
 <Link to={base} aria-current={!panel?'page':undefined}>{page==='vad'?'Voice activity detection':'Tools'}</Link>
 <Link to={page==='vad'?'/vad#barge-in':'/tools?tab=mcp'} aria-current={panel?'page':undefined}>{page==='vad'?'Barge-in':'MCP'}</Link>
 </nav><Suspense fallback={<p role="status">Loading settings…</p>}>{body}</Suspense></div>;
}
