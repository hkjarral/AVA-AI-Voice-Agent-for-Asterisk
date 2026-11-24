import { lazy, Suspense } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Skeleton } from '../components/ui';
import Home from './home/Home';

const Topology = lazy(() => import('./DashboardTopology'));

export default function Dashboard() {
    const [params] = useSearchParams();
    if (params.get('view') !== 'topology') return <Home />;
    return (
        <>
            <Link className="inline-block px-4 py-2 text-sm text-brand-text underline" to="/">
                Back to Home
            </Link>
            <Suspense fallback={<Skeleton />}>
                <Topology />
            </Suspense>
        </>
    );
}
