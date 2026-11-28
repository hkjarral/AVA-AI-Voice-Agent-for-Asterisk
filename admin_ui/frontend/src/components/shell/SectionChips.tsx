import { useEffect, useState } from 'react';
export function SectionChips({sections}: {sections: readonly {id:string;label:string}[]}) {
 const [active,setActive]=useState(sections[0]?.id);
 useEffect(()=>{
  const nodes=sections.map(section=>document.getElementById(section.id)).filter((node):node is HTMLElement=>Boolean(node));
  nodes.forEach(node=>node.classList.add('scroll-mt-24'));
  if(typeof IntersectionObserver==='undefined')return;
  const observer=new IntersectionObserver(entries=>{const entry=entries.find(item=>item.isIntersecting);if(entry)setActive(entry.target.id);},{rootMargin:'-10% 0px -65% 0px'});
  nodes.forEach(node=>observer.observe(node));return()=>observer.disconnect();
 },[sections]);
 return <nav aria-label="Form sections" className="flex flex-wrap gap-2">{sections.map(section=><button key={section.id} type="button" aria-current={active===section.id?'location':undefined} onClick={()=>{setActive(section.id);document.getElementById(section.id)?.scrollIntoView({behavior:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?'instant':'smooth',block:'start'});}} className={`rounded-full border px-3 py-1.5 text-sm ${active===section.id?'bg-primary text-primary-foreground':'bg-card text-muted-foreground hover:bg-accent'}`}>{section.label}</button>)}</nav>;
}
