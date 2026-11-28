const ts = require('typescript');
const {createHash}=require('node:crypto');
function auditTooltips(source, filename) {
 const file=ts.createSourceFile(filename,source,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
 const failures=[];
 const name=node=>node.tagName?.getText(file);
 const opening=node=>ts.isJsxElement(node)?node.openingElement:node;
 const staticString=expression=>{
  if(ts.isParenthesizedExpression(expression))return staticString(expression.expression);
  if(ts.isStringLiteral(expression)||ts.isNoSubstitutionTemplateLiteral(expression))return expression.text;
  if(ts.isBinaryExpression(expression)&&expression.operatorToken.kind===ts.SyntaxKind.PlusToken){
   const left=staticString(expression.left),right=staticString(expression.right);
   if(left!==null&&right!==null)return left+right;
  }
  return null;
 };
 const hasText=attribute=>{
  const value=attribute.initializer;
  if(!value)return false;
  if(ts.isStringLiteral(value))return value.text.trim().length>0;
  if(ts.isJsxExpression(value)&&value.expression){
   let expression=value.expression;
   while(ts.isParenthesizedExpression(expression))expression=expression.expression;
   if(expression.kind===ts.SyntaxKind.NullKeyword||expression.kind===ts.SyntaxKind.FalseKeyword||
      (ts.isIdentifier(expression)&&expression.text==='undefined'))return false;
   const text=staticString(expression);
   return text===null||text.trim().length>0;
  }
  return false;
 };
 const help=node=>{
  let found=false;
  const visit=n=>{if((ts.isJsxOpeningElement(n)||ts.isJsxSelfClosingElement(n))&&name(n)==='HelpTooltip'&&n.attributes.properties.some(p=>ts.isJsxAttribute(p)&&p.name.text==='content'&&hasText(p)))found=true;ts.forEachChild(n,visit);};visit(node);return found;
 };
 // A dedicated wrapper may put help outside a native label to keep its control association intact.
 const controls = new Set(['input','select','textarea','meter','progress','output','button','Toggle','TextInput','Select','TextArea']);
 const attribute = (node, key) => opening(node).attributes.properties.find(p=>ts.isJsxAttribute(p)&&p.name.text===key);
 const attributeValue = attr => {
  if (!attr?.initializer) return null;
  if (ts.isStringLiteral(attr.initializer)) return 'text:' + attr.initializer.text;
  if (ts.isJsxExpression(attr.initializer) && attr.initializer.expression) return 'expression:' + attr.initializer.expression.getText(file);
  return null;
 };
 const pairedWrapperHelp = (node, wrapper) => {
  if (!wrapper || !ts.isJsxElement(wrapper) || !['div','span'].includes(name(wrapper.openingElement))) return false;
  const children=wrapper.children.filter(child=>!(ts.isJsxText(child)&&!child.text.trim())&&!(ts.isJsxExpression(child)&&!child.expression));
  if (children.some(child=>!ts.isJsxElement(child)&&!ts.isJsxSelfClosingElement(child))) return false;
  const labels=[], fields=[], helpers=[];
  const collect=child=>{
   if (ts.isJsxElement(child)||ts.isJsxSelfClosingElement(child)) {
    const tag=name(opening(child));
    if (['label','Field','FormField'].includes(tag)) labels.push(child);
    if (controls.has(tag)) fields.push(child);
    if (tag==='HelpTooltip') helpers.push(child);
   }
   ts.forEachChild(child,collect);
  };
  collect(wrapper);
  if (labels.length!==1 || name(opening(labels[0]))!=='label' || fields.length!==1 || helpers.length!==1) return false;
  const [label]=labels, [control]=fields, [tooltip]=helpers;
  const directCaption=children.includes(label)&&children.includes(tooltip);
  const caption=children.find(child=>{
   if (!ts.isJsxElement(child)||!['div','span'].includes(name(child.openingElement))) return false;
   const items=child.children.filter(item=>!(ts.isJsxText(item)&&!item.text.trim())&&!(ts.isJsxExpression(item)&&!item.expression));
   return items.length===2&&items.includes(label)&&items.includes(tooltip);
  });
  if (!directCaption && !caption) return false;
  const content=attribute(tooltip,'content');
  if (!content||!hasText(content)) return false;
  const target=attributeValue(attribute(label,'htmlFor'));
  const id=attributeValue(attribute(control,'id'));
  let inLabel=false;
  for (let parent=control.parent;parent&&parent!==wrapper;parent=parent.parent) if (parent===label) inLabel=true;
  if (inLabel) {
   if (!directCaption || children.length!==2 || (target!==null && target!==id)) return false;
  } else {
   if (target===null || target!==id) return false;
   if (caption) return children.length===2&&children.includes(control)&&(node===label||node===control);
   if (children.length!==3) return false;
   // The third child may retain a decorated input container, but must own the sole matched control.
   const container=children.find(child=>child!==label&&child!==tooltip);
   if (container!==control) {
    if (!ts.isJsxElement(container)||!['div','span'].includes(name(container.openingElement))) return false;
    let contained=false;
    for (let parent=control.parent;parent&&parent!==wrapper;parent=parent.parent) if (parent===container) contained=true;
    if (!contained) return false;
   }
  }
  return node===label || node===control;
 };
 const siblingHelp = node => pairedWrapperHelp(node,node.parent)||pairedWrapperHelp(node,node.parent?.parent);
 const visit=node=>{
  if(ts.isJsxElement(node)||ts.isJsxSelfClosingElement(node)){
   const tag=opening(node);const n=name(tag);
   const nativeNamed=['input','select','textarea'].includes(n) && tag.attributes.properties.some(p=>ts.isJsxAttribute(p)&&['aria-label','aria-labelledby'].includes(p.name.text));
   let insideField=false;
   for(let parent=node.parent;parent;parent=parent.parent){if(ts.isJsxElement(parent)&&['label','Field','FormField'].includes(name(parent.openingElement)))insideField=true;}
   if(n==='label'||n==='FormField'||n==='Field'||(nativeNamed&&!insideField)){
    const wrappedHelp=(n==='Field'||n==='FormField') && tag.attributes.properties.some(p=>ts.isJsxAttribute(p)&&p.name.text==='help'&&hasText(p));
    // FormField owns its help; a native label may instead use one dedicated sibling helper.
    if(!help(node)&&!wrappedHelp&&!siblingHelp(node))failures.push({line:file.getLineAndCharacterOfPosition(node.getStart(file)).line+1,kind:n,key:createHash('sha256').update(node.getText(file).replace(/\s+/g,' ').trim()).digest('hex')});
   }
  }
  ts.forEachChild(node,visit);
 };visit(file);return failures;
}
module.exports={auditTooltips};
