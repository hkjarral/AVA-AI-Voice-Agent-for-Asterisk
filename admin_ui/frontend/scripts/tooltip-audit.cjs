const ts = require('typescript');
const {createHash}=require('node:crypto');
function auditTooltips(source, filename) {
 const file=ts.createSourceFile(filename,source,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
 const failures=[];
 const name=node=>node.tagName?.getText(file);
 const opening=node=>ts.isJsxElement(node)?node.openingElement:node;
 const hasText=attribute=>{
  const value=attribute.initializer;
  if(!value)return false;
  if(ts.isStringLiteral(value))return value.text.trim().length>0;
  if(ts.isJsxExpression(value)&&value.expression){
   if(ts.isStringLiteral(value.expression))return value.expression.text.trim().length>0;
   return value.expression.kind!==ts.SyntaxKind.NullKeyword && value.expression.kind!==ts.SyntaxKind.FalseKeyword;
  }
  return false;
 };
 const help=node=>{
  let found=false;
  const visit=n=>{if((ts.isJsxOpeningElement(n)||ts.isJsxSelfClosingElement(n))&&name(n)==='HelpTooltip'&&n.attributes.properties.some(p=>ts.isJsxAttribute(p)&&p.name.text==='content'&&hasText(p)))found=true;ts.forEachChild(n,visit);};visit(node);return found;
 };
 const visit=node=>{
  if(ts.isJsxElement(node)||ts.isJsxSelfClosingElement(node)){
   const tag=opening(node);const n=name(tag);
   const nativeNamed=['input','select','textarea'].includes(n) && tag.attributes.properties.some(p=>ts.isJsxAttribute(p)&&['aria-label','aria-labelledby'].includes(p.name.text));
   let insideField=false;
   for(let parent=node.parent;parent;parent=parent.parent){if(ts.isJsxElement(parent)&&['label','Field','FormField'].includes(name(parent.openingElement)))insideField=true;}
   if(n==='label'||n==='FormField'||n==='Field'||(nativeNamed&&!insideField)){
    const wrappedHelp=(n==='Field'||n==='FormField') && tag.attributes.properties.some(p=>ts.isJsxAttribute(p)&&p.name.text==='help'&&hasText(p));
    // Native labels need help in the same label; FormField is the explicit field boundary.
    if(!help(node)&&!wrappedHelp)failures.push({line:file.getLineAndCharacterOfPosition(node.getStart(file)).line+1,kind:n,key:createHash('sha256').update(node.getText(file).replace(/\s+/g,' ').trim()).digest('hex')});
   }
  }
  ts.forEachChild(node,visit);
 };visit(file);return failures;
}
module.exports={auditTooltips};
