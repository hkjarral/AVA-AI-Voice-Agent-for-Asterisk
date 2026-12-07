/// <reference types="vite/client" />
import {expect, it} from 'vitest';

// Create and save errors are click results: they go through notify(), never inline beside header buttons,
// and the legacy "Failed to save configuration" toast is not fired alongside SaveBar's error toast.
const sources = import.meta.glob<string>(['/src/components/agents/AgentForm.tsx', '/src/pages/PipelinesPage.tsx', '/src/pages/ProvidersPage.tsx', '/src/pages/ProfilesPage.tsx'],
    {eager:true,query:'?raw',import:'default'});

it.each(Object.keys(sources))('%s reports click results through notify', file => {
    expect(sources[file]).not.toMatch(/form\.error instanceof Error && \(?\s*<p role="alert">/);
    expect(sources[file]).not.toMatch(/toast\.error\('Failed to save configuration'/);
    expect(sources[file]).toMatch(/notify\('error'/);
});
