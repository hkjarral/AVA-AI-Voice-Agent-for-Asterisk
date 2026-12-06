export const api = '/api/knowledge';
export const noteUrl = (path: string) => api + '/notes/' + path.split('/').map(encodeURIComponent).join('/');
export const match = (hash: string) => ({ headers: { 'If-Match': '"' + hash + '"' } });
export type Tree = { folders: string[]; notes: { path: string; title: string; folder: string }[] };
export type Copy = { id: string; sha256: string | null; size: number; readable: boolean };
export type Note = {
    path: string;
    title: string;
    source: string;
    effective: string | null;
    text: string;
    sha256: string;
    warnings: string[];
    recovered_copies: Copy[];
};
export function detail(error: unknown, fallback: string) {
    const info = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
    return typeof info === 'string' ? info : fallback;
}
export function markdownParts(text: string, warnings: string[]) {
    const envelope = /^(\uFEFF?---[ \t]*\r?\n)([\s\S]*?)(^---[ \t]*(?:\r?\n|$))/m.exec(text);
    // Multiline, quoted and tagged metadata remains directly editable as raw Markdown.
    const valid = !warnings.some(w => w.toLowerCase().includes('front matter'));
    if (
        !valid ||
        (envelope && envelope.index !== 0) ||
        (text.replace(/^\uFEFF/, '').startsWith('---') && !envelope)
    )
        return { header: '', body: text, raw: true };
    if (!envelope) return { header: '', body: text, raw: false };
    const simple = envelope[2]
        .split(/\r?\n/)
        .every(line => !line.trim() || /^#/.test(line) || /^[\w-]+:\s*(?![|>])[\S ].*$/.test(line));
    return simple
        ? { header: envelope[0], body: text.slice(envelope[0].length), raw: false }
        : { header: '', body: text, raw: true };
}
export function withMetadata(header: string, body: string, fields: Record<string, string>) {
    if (!Object.keys(fields).length) return header + body;
    const newline = header.includes('\r\n') ? '\r\n' : '\n';
    const lines = header ? header.split(/\r?\n/).slice(1) : [];
    const end = lines.findIndex(line => /^---[ \t]*$/.test(line));
    const retained = end < 0 ? [] : lines.slice(0, end);
    for (const [key, value] of Object.entries(fields)) {
        const pos = retained.findIndex(line => line.startsWith(key + ':'));
        if (value) {
            const line = key + ': ' + JSON.stringify(value);
            if (pos === -1) retained.push(line);
            else retained[pos] = line;
        } else if (pos >= 0) retained.splice(pos, 1);
    }
    return (
        (header.startsWith('\uFEFF') ? '\uFEFF' : '') + ['---', ...retained, '---', ''].join(newline) + body
    );
}
