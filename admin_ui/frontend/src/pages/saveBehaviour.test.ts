/// <reference types="vite/client" />
import ts from 'typescript';
import {expect, it} from 'vitest';

const sources = import.meta.glob<string>(['/src/**/*.tsx', '!/src/**/*.test.tsx'], {eager:true,query:'?raw',import:'default'});

// Every config editor is exercised through its mounted payload test as well.
// These are independent actions, including applying an already-persisted revision.
const allowed:Record<string, readonly string[]> = {
    'components/agents/AgentForm': ['Create agent'],
    'pages/Advanced/BargeInPage': ['Apply Changes'],
    'pages/Advanced/LLMPage': [],
    'pages/Advanced/RawYamlPage': [],
    'pages/Advanced/StreamingPage': ['Apply Changes'],
    'pages/Advanced/TransportPage': ['Apply Changes'],
    'pages/Advanced/VADPage': ['Apply Changes'],
    'pages/MCPPage': ['Save Server'], // Commits an inner dialog to the page draft.
    'pages/PipelinesPage': ['Create pipeline'],
    'pages/ProfilesPage': ['Apply Changes','Create profile'],
    'pages/ProvidersPage': ['Create provider'],
    'pages/System/EnvPage': ['Apply Changes','Apply changes'], // Header action and the pending-apply banner run the same apply.
    'pages/System/UsersPage': ['Create user','Save access','Save password'], // Independent account operations.
    'pages/ToolsPage': ['Apply Changes'],
};

function inspect(file:string) {
    const source = sources['/src/'+file+'.tsx'];
    const ast = ts.createSourceFile(file+'.tsx',source,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
    const bars:string[] = [];
    const headers:string[] = [];
    const buttons:string[] = [];
    function collect(node:ts.Node) {
        if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
            const el = ts.isJsxElement(node) ? node.openingElement : node;
            const tag = el.tagName.getText(ast);
            const attrs = el.attributes.properties.filter(ts.isJsxAttribute);
            if (tag==='SaveBar' && !attrs.some(a=>a.name.getText(ast)==='receiptOnly')) {
                let next:ts.Node|undefined=node.parent;
                while(next && !ts.isJsxAttribute(next)) next=next.parent;
                bars.push(next?.name.getText(ast) ?? 'outside a header');
                const owner=next?.parent?.parent;
                headers.push(owner && (ts.isJsxOpeningElement(owner)||ts.isJsxSelfClosingElement(owner)) ? owner.tagName.getText(ast) : 'outside a header');
            }
            if (['button','Button','IconButton'].includes(tag)) {
                const check=(text:string) => {
                    const name=text.trim();
                    if (/^(?:save|apply|update|create|set active)(?:\s|$)/i.test(name)) buttons.push(name);
                };
                const label=(n:ts.Node) => {
                    if (ts.isJsxElement(n)) n.children.forEach(label);
                    else if (ts.isJsxText(n) || ts.isStringLiteralLike(n)) check(n.text);
                    else if(ts.isConditionalExpression(n)) {label(n.whenTrue);label(n.whenFalse);}
                    else if(ts.isParenthesizedExpression(n)) label(n.expression);
                    else if(ts.isJsxExpression(n) && n.expression) label(n.expression);
                    else if(ts.isIdentifier(n)) {
                        // Resolve a directly bound computed label, e.g. Transport's buttonLabel.
                        const declaration = (d:ts.Node) => {
                            if(ts.isVariableDeclaration(d) && d.name.getText(ast)===n.getText(ast) && d.initializer) label(d.initializer);
                            else ts.forEachChild(d,declaration);
                        };
                        ts.forEachChild(ast,declaration);
                    }
                };
                for (const a of attrs) if (['aria-label','label','title'].includes(a.name.getText(ast)) && a.initializer) label(a.initializer);
                if(ts.isJsxElement(node)) node.children.forEach(label);
            }
        }
        ts.forEachChild(node,collect);
    }
    collect(ast);
    return {bars,buttons,headers};
}

it.each(Object.keys(allowed))('%s routes settings writes through its header save bar', file=>{
    const {bars,buttons,headers} = inspect(file);
    if (file==='pages/System/UsersPage') expect(bars).toEqual([]);
    else if (file==='pages/PipelinesPage') expect(bars).toEqual(['actions','actions']);
    else expect(bars).toEqual([['pages/ProvidersPage','pages/ProfilesPage'].includes(file)?'headerActions':'actions']);
    if(file==='pages/PipelinesPage')expect(headers).toEqual(['PageHeader','SettingsPage']);
    expect(buttons.filter(name=>!allowed[file].includes(name))).toEqual([]);
});

it('inventories new pages that write the YAML or environment config', () => {
    const writers = Object.entries(sources).filter(([path,source]) =>
        path.startsWith('/src/pages/') && /\.(?:post|put|patch)\s*\(\s*['"`][^'"`]*\/api\/config\/(?:env|yaml)\b/.test(source)
    ).map(([path])=>path.slice(5,-4));
    // Model activation can persist the detected chat format as one step of switching a model.
    expect(writers.filter(file=>!(file in allowed) && file!=='pages/System/ModelsPage')).toEqual([]);
});
