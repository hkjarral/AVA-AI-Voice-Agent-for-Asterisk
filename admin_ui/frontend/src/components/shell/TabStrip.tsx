import { useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
export interface PageTab {id: string; label: string; help?: string}
export function TabStrip({tabs, label='Page sections', defaultId, param='tab', onSelect}: {tabs: readonly PageTab[]; label?: string; /** Tab selected without a matching param (default: the first). */ defaultId?: string;
 /** URL parameter holding the tab (default `tab`). */ param?: string; /** Called with the chosen tab id after the URL is updated. */ onSelect?: (id: string) => void}) {
 const [params,setParams]=useSearchParams(); const refs=useRef<(HTMLButtonElement|null)[]>([]);
 const selected=tabs.find(tab=>tab.id===params.get(param))?.id ?? defaultId ?? tabs[0]?.id;
 const select=(index:number)=>{const next=new URLSearchParams(params); next.set(param,tabs[index].id);setParams(next);onSelect?.(tabs[index].id);refs.current[index]?.focus();};
 return <div role="tablist" aria-label={label} className="flex shrink-0 gap-5 overflow-x-auto border-b">{tabs.map((tab,index)=><button key={tab.id} ref={el=>{refs.current[index]=el;}} type="button" role="tab" aria-selected={selected===tab.id} tabIndex={selected===tab.id?0:-1} onClick={()=>select(index)} onKeyDown={event=>{
  let next=index; if(event.key==='ArrowRight')next=(index+1)%tabs.length;else if(event.key==='ArrowLeft')next=(index+tabs.length-1)%tabs.length;else if(event.key==='Home')next=0;else if(event.key==='End')next=tabs.length-1;else return;
  event.preventDefault();select(next);
 }} className={`shrink-0 border-b-2 px-1 py-3 text-sm font-medium focus-visible:outline-ring ${selected===tab.id?'border-primary text-foreground':'border-transparent text-muted-foreground hover:text-foreground'}`}>{tab.label}</button>)}</div>;
}
