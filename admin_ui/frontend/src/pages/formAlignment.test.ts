/// <reference types="vite/client" />
import {expect, it} from 'vitest';

// D94: form pages start at the page's left edge in a 1152 px column.
const sources = import.meta.glob<string>([
    '/src/components/agents/AgentForm.tsx', '/src/pages/AgentBuildPage.tsx', '/src/components/shell/SettingsPage.tsx',
    '/src/pages/System/AsteriskPage.tsx', '/src/pages/Wizard.tsx', '/src/pages/HelpPage.tsx',
], {eager:true,query:'?raw',import:'default'});
const columns: Record<string, RegExp> = {
    '/src/components/agents/AgentForm.tsx': /<div className="max-w-6xl space-y-6 pb-6">/,
    '/src/pages/AgentBuildPage.tsx': /<div className="max-w-6xl space-y-5 p-4 sm:p-6">/,
    '/src/components/shell/SettingsPage.tsx': /<div className="w-full max-w-6xl space-y-6">/,
    '/src/pages/System/AsteriskPage.tsx': /return <div className="max-w-6xl space-y-6 p-6">/,
    '/src/pages/Wizard.tsx': /flex items-center justify-start p-4">\s*<div className="max-w-6xl w-full/,
    '/src/pages/HelpPage.tsx': /return \(\s*<div className="max-w-6xl space-y-6">/,
};

it.each(Object.keys(columns))('%s left-aligns its form column at max-w-6xl', file => {
    expect(sources[file]).toMatch(columns[file]);
    expect(sources[file]).not.toMatch(/className="[^"]*\bmx-auto\b[^"]*\bmax-w-(?:3|4|5|6)xl/);
});
