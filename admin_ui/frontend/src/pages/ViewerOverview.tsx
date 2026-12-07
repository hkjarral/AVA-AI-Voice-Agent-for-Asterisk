import { useEffect, useState } from 'react';
import axios from 'axios';
import { Link, useSearchParams } from 'react-router-dom';
import Home from './home/ViewerHome';
import { PageHeader } from '../components/ui';

type View = 'Dashboard' | 'Agents' | 'Providers';
const endpoints: Record<View, string> = {
    Dashboard: '/api/system/live-status',
    Agents: '/api/agents',
    Providers: '/api/providers/health',
};
type Row = { name: string; status: string };

export default function ViewerOverview({ page }: { page: View }) {
    const [params] = useSearchParams();
    if (page === 'Dashboard' && params.get('view') !== 'topology') return <Home />;
    return <Overview page={page} />;
}

function Overview({ page }: { page: View }) {
    const [rows, setRows] = useState<Row[] | null>(null);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        const controller = new AbortController();
        setRows(null);
        setFailed(false);
        axios
            .get(endpoints[page], { signal: controller.signal })
            .then(({ data }) => {
                if (controller.signal.aborted) return;
                if (page === 'Agents') {
                    setRows(
                        data.map(
                            (agent: {
                                slug: string;
                                display_name: string;
                                is_active: boolean;
                            }) => ({
                                name: agent.display_name || agent.slug,
                                status: agent.is_active ? 'Active' : 'Inactive',
                            })
                        )
                    );
                } else {
                    const components: Record<string, { state?: string; status?: string }> =
                        page === 'Providers' ? data.providers : data.components;
                    setRows(
                        Object.entries(components || {}).map(([name, component]) => ({
                            name,
                            status: component.state || component.status || 'Unknown',
                        }))
                    );
                }
            })
            .catch(() => {
                if (!controller.signal.aborted) setFailed(true);
            });
        return () => controller.abort();
    }, [page]);
    return (
        <section className="space-y-4">
            <PageHeader
                title={page === 'Dashboard' ? 'Live System Topology' : page}
                readiness={rows ? {label: `${rows.length} ${rows.length === 1 ? 'entry' : 'entries'}`, facts: []} : undefined}
                actions={page === 'Dashboard' && (
                    <Link to="/" className="text-sm text-brand-text underline">
                        Back to Dashboard
                    </Link>
                )}
            />
            {failed ? (
                <p role="alert">Could not load {page.toLowerCase()}.</p>
            ) : !rows ? (
                <p role="status">Loading…</p>
            ) : !rows.length ? (
                <p role="status">No entries available.</p>
            ) : (
                <dl className="divide-y rounded-lg border">
                    {rows.map((row, i) => (
                        <div key={i} className="flex justify-between gap-4 px-4 py-3">
                            <dt>{row.name}</dt>
                            <dd>{row.status}</dd>
                        </div>
                    ))}
                </dl>
            )}
        </section>
    );
}
