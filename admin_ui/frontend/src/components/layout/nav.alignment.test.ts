import { expect, it } from 'vitest';
import { NAV, visibleItem } from './nav';
it('uses the approved sidebar order without old captions',()=>{
 const groups=NAV.filter(group=>['Overview','Configuration','System','Developer'].includes(group.title));
 expect(groups.map(group=>[group.title,group.items.map(item=>item.label)])).toEqual([
 ['Overview',['Dashboard','Call history','Call scheduling','Setup']],
 ['Configuration',['Agents','Providers','Pipelines','Tools','Knowledge','AVA Bot','Models','Audio transport','Audio profiles','Call recording','Voice activity detection','Streaming']],
 ['System',['Environment','Docker','Updates','Logs','Users','Change history']],
 ['Developer',['Raw configuration','Terminal']],
 ]);
 expect(NAV.some(group=>['Core Configuration','Advanced Settings'].includes(group.title))).toBe(false);
});
it('retains authorization requirements on sensitive destinations',()=>{
 const viewer={isAdmin:false,capabilities:['config.read']};
 for(const path of ['/tools','/models','/transport','/setup','/yaml','/terminal']) {
  const item=NAV.flatMap(group=>group.items).find(item=>item.path===path)!;
  expect(item).toBeDefined();expect(visibleItem(item,viewer)).toBe(false);
 }
});
