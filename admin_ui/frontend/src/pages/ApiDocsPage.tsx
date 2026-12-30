import { useEffect, useState } from 'react';
import axios from 'axios';
import { Button, PageHeader, TextInput } from '../components/ui';
import { LoadingSpinner } from '../components/ui/LoadingSpinner';

type Entry = { kind: string; name: string; summary: string; definition: unknown };
type Schema = {
    paths: Record<string, Record<string, { summary?: string }>>;
    components?: { schemas?: Record<string, unknown> };
};

function entries(schema: Schema): Entry[] {
    const items: Entry[] = [];
    for (const [path, operations] of Object.entries(schema.paths)) {
        for (const [method, operation] of Object.entries(operations)) {
            if (!/^(get|post|put|patch|delete|head|options|trace)$/.test(method)) continue;
            items.push({ kind: method.toUpperCase(), name: path, summary: operation.summary ?? '', definition: operation });
        }
    }
    for (const [name, definition] of Object.entries(schema.components?.schemas ?? {})) {
        items.push({ kind: 'Schema', name, summary: '', definition });
    }
    return items;
}

export default function ApiDocsPage() {
    const [items, setItems] = useState<Entry[] | null>(null);
    const [query, setQuery] = useState('');
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);

    useEffect(() => {
        const controller = new AbortController();
        const { signal } = controller;
        // Use the same authenticated client as the rest of Admin. Never execute operations or follow schema URLs.
        axios.get<Schema>('/openapi.json', { signal, timeout: 15000 })
            .then(({ data }) => {
                if (!signal.aborted) setItems(entries(data));
            })
            .catch(() => {
                if (!signal.aborted) setFailed(true);
            });
        return () => controller.abort();
    }, [attempt]);

    const search = query.trim().toLowerCase();
    const matches = items?.filter(({ kind, name, summary }) =>
        [kind, name, summary].join(' ').toLowerCase().includes(search)
    );
    return (
        <div className="space-y-5">
            <PageHeader title="API Docs" description="Read-only reference for this server’s Admin API. Expand an entry to see its OpenAPI definition." />
            {failed ? (
                <div role="alert" className="space-y-3">
                    <p>Could not load API Docs. Check that documentation is enabled and you still have administrator access.</p>
                    <Button onClick={() => { setFailed(false); setAttempt(value => value + 1); }}>Retry</Button>
                </div>
            ) : !matches ? <LoadingSpinner /> : (
                <>
                    <TextInput type="search" aria-label="Search API Docs" placeholder="Search by method, path, summary or schema name"
                        value={query} onChange={event => setQuery(event.target.value)} />
                    <p className="text-sm text-muted-foreground" role="status">{matches.length} of {items?.length} entries</p>
                    <div className="divide-y divide-border rounded-lg border border-border">
                        {matches.map(({ kind, name, summary, definition }) => (
                            <details key={kind + ' ' + name}>
                                <summary className="cursor-pointer break-words p-3 hover:bg-surface-2">
                                    <span className="mr-3 text-xs font-semibold text-brand-text">{kind}</span>
                                    <code className="break-all text-sm">{name}</code>
                                    {summary && <span className="ml-3 text-sm text-muted-foreground">{summary}</span>}
                                </summary>
                                <pre className="max-h-96 overflow-auto bg-surface-2 p-4 text-xs">{JSON.stringify(definition, null, 2)}</pre>
                            </details>
                        ))}
                    </div>
                </>
            )}
        </div>
    );
}
