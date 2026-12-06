/// <reference types="vite/client" />
import {expect, it} from 'vitest';

// Owner rule: obvious credential and name fields carry no help glyph (baselined in tooltip-baseline.json).
const sources = import.meta.glob<string>(['/src/pages/LoginPage.tsx', '/src/pages/System/UsersPage.tsx', '/src/pages/System/ApiTokensCard.tsx'],
    {eager:true,query:'?raw',import:'default'});
const helpFor = (file: string, field: RegExp) => {
    const source = sources[file];
    const start = source.search(field);
    expect(start).toBeGreaterThan(-1);
    // The field's own wrapper ends at the next closing div.
    return /<HelpTooltip/.test(source.slice(start, source.indexOf('</div>', start)));
};

it.each([
    ['/src/pages/LoginPage.tsx', /htmlFor="username"/],
    ['/src/pages/LoginPage.tsx', /htmlFor="password"/],
    ['/src/pages/System/UsersPage.tsx', /<label>Username</],
    ['/src/pages/System/UsersPage.tsx', /'Password':'New password'/],
    ['/src/pages/System/ApiTokensCard.tsx', /Token name/],
] as const)('%s keeps %s free of a help glyph', (file, field) => {
    expect(helpFor(file, field)).toBe(false);
});
