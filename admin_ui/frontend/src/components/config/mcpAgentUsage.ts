import type {ToolServerStatus} from './ToolDirectoryNavigation';
export interface ToolAgent {slug:string;display_name:string;tools_json?:string|null}
export function agentsUsingServer(id:string,status:ToolServerStatus|null,agents:ToolAgent[]) {
 const names=new Set([...(status?.servers?.[id]?.registered_tools||[]),...Object.entries(status?.tool_routes||{}).filter(([,route])=>route.server===id).map(([name])=>name)]);
 return agents.filter(agent=>{
  let tools:unknown;try{tools=JSON.parse(agent.tools_json||'[]');}catch{return false;}
  const allowed=Array.isArray(tools)?tools:tools&&typeof tools==='object'?Object.keys(tools).filter(name=>(tools as Record<string,unknown>)[name]!==false):[];
  return allowed.some(name=>typeof name==='string'&&names.has(name));
 });
}
