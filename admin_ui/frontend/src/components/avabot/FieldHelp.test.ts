import ts from 'typescript';
import {expect,it} from 'vitest';
// @ts-expect-error The runtime audit script is CommonJS without TypeScript declarations.
import {auditTooltips} from '../../../scripts/tooltip-audit.cjs';
const sources=import.meta.glob<string>(['./*.tsx','!./*.test.tsx','../chat/AssistantActivity.tsx'],{eager:true,query:'?raw',import:'default'});
it('provides field help across every bot leaf and native-channel secret helper',()=>{
 const missing:string[]=[];
 for(const [path,source] of Object.entries(sources)){
  missing.push(...auditTooltips(source,path).map((row:{line:number})=>`${path}:${row.line}`));
  const ast=ts.createSourceFile(path,source,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
  const visit=(node:ts.Node)=>{
   if(ts.isJsxSelfClosingElement(node)&&['SecretInput','FormInput','FormSelect','FormSwitch'].includes(node.tagName.getText(ast))){
    const attrs=node.attributes.properties.filter(ts.isJsxAttribute);
    if(attrs.some(attr=>attr.name.getText(ast)==='label')&&!attrs.some(attr=>attr.name.getText(ast)==='tooltip'&&attr.initializer))missing.push(path+':'+node.tagName.getText(ast));
   }
   if(ts.isJsxElement(node)&&node.openingElement.tagName.getText(ast)==='label'&&node.getText(ast).includes('<HelpTooltip'))missing.push(path+':interactive help inside label');
   ts.forEachChild(node,visit);
  };
  visit(ast);
 }
 expect(missing).toEqual([]);
});
