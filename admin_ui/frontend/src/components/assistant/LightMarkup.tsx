import type { ReactNode } from 'react';

// The chat style's light markup (D137): *bold* for the key figure and "- " dash lists. Everything else is plain text.
const BOLD = /(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])/g;
const ITEM = /^\s*- /;

function inline(text: string, key: string): ReactNode[] {
    const out: ReactNode[] = [];
    let last = 0;
    for (const match of text.matchAll(BOLD)) {
        const start = match.index ?? 0;
        if (start > last) out.push(text.slice(last, start));
        out.push(<strong key={`${key}-${start}`}>{match[1]}</strong>);
        last = start + match[0].length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
}

type Block = { list: boolean; lines: string[] };

export default function LightMarkup({ text }: { text: string }) {
    const blocks: Block[] = [];
    for (const line of text.split('\n')) {
        const list = ITEM.test(line);
        const current = blocks[blocks.length - 1];
        if (current && current.list === list) current.lines.push(line);
        else blocks.push({ list, lines: [line] });
    }
    const rendered = blocks.map((block, index) => block.list
        ? <ul key={index} className="list-disc pl-5">
            {block.lines.map((line, item) => <li key={item}>{inline(line.replace(ITEM, ''), `${index}-${item}`)}</li>)}
        </ul>
        : <p key={index} className="whitespace-pre-wrap">{inline(block.lines.join('\n'), String(index))}</p>);
    return rendered.length === 1 ? rendered[0] : <div className="space-y-2">{rendered}</div>;
}
