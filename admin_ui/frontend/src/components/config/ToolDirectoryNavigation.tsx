import axios from 'axios';
import {TabStrip} from '../shell/TabStrip';
import HelpTooltip from '../ui/HelpTooltip';
import {useQuery} from '../../lib/query';
export const toolDirectoryTabs=[{id:'in-call',label:'In-call'},{id:'pre-call',label:'Pre-call'},{id:'post-call',label:'Post-call'},{id:'mcp',label:'MCP servers'},{id:'catalog',label:'Catalog'}] as const;
export function ToolDirectoryTabs(){return <TabStrip tabs={toolDirectoryTabs} label="Tool sections"/>;}
export type ToolServerStatus={enabled?:boolean;servers?:Record<string,{up?:boolean;last_error?:string|null;discovered_tools?:string[];registered_tools?:string[]}>;tool_routes?:Record<string,{server:string;tool:string}>};
type ToolDocument={tools?:Record<string,{enabled?:boolean;kind?:string;phase?:string}>;in_call_tools?:Record<string,{enabled?:boolean;kind?:string;phase?:string}>;mcp?:{servers?:Record<string,unknown>}};
export function ToolDirectoryCounts({config,status}:{config:ToolDocument;status?:ToolServerStatus|null}) {
 const builtin=useQuery<{name:string;enabled:boolean}[]>('tools/builtin-counts',async()=>{const {data}=await axios.get('/api/tools/builtin');if(!Array.isArray(data))throw new Error('Tool counts unavailable');return data;},{staleMs:15000});
 const serverStatus=useQuery<ToolServerStatus>('tools/mcp-counts',async()=>(await axios.get('/api/mcp/status')).data,{enabled:status===undefined,staleMs:15000});
 const current=status===undefined?serverStatus.data:status;
 const custom=[...Object.values(config.tools||{}),...Object.values(config.in_call_tools||{})].filter(tool=>tool&&tool.kind&&['pre_call','in_call','post_call'].includes(tool.phase||''));
 const enabled=builtin.data?builtin.data.filter(tool=>config.tools?.[tool.name]?.enabled??tool.enabled).length+custom.filter(tool=>tool.enabled!==false).length:'—';
 const mcpTools=current?.tool_routes?Object.keys(current.tool_routes).length:current?.servers?new Set(Object.values(current.servers).flatMap(server=>server.registered_tools||[])).size:'—';
 return <div className="inline-flex flex-wrap items-center gap-1">{builtin.data?.length??'—'} built-in · {Object.keys(config.mcp?.servers||{}).length} MCP servers · {enabled} enabled · {custom.length} custom (HTTP · A2A · Pushover) · {mcpTools} MCP tools<HelpTooltip content="A quick count of the tools AVA knows about. Enabled counts built-in and custom tool defaults; unavailable counts are shown as a dash."/></div>;
}
