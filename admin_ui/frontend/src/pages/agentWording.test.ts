/// <reference types="vite/client" />
import ts from 'typescript';
import {expect, it} from 'vitest';

const files = import.meta.glob<string>(['/src/**/*.tsx', '!/src/**/*.test.tsx'], {
    eager:true, query:'?raw', import:'default',
});

it('names the configured voice agent in operator-facing labels and help', () => {
    const matches:string[] = [];
    for (const [file, text] of Object.entries(files)) {
        const ast = ts.createSourceFile(file,text,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
        const visit = (node:ts.Node) => {
            if (ts.isJsxText(node) || ts.isStringLiteralLike(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
                const value = node.text.trim();
                // The legacy CSV column and model token-window label have distinct technical meanings.
                const technical = (file.endsWith('/CallSchedulingPage.tsx') && value==='context' && ts.isJsxText(node)) ||
                    (file.endsWith('/System/ModelsPage.tsx') && value==='Context');
                const label = ts.isJsxText(node) || (ts.isStringLiteralLike(node) && ts.isJsxAttribute(node.parent));
                if (!technical && ((label && /^contexts?$/i.test(value)) ||
                    /\b(per[- ]context|select context|all contexts|context tools|include context tag|by a context|every context|pipeline\/context)s?\b/i.test(value))) {
                    matches.push(file+': '+value);
                }
            }
            ts.forEachChild(node, visit);
        };
        visit(ast);
    }
    expect(matches).toEqual([]);
});
