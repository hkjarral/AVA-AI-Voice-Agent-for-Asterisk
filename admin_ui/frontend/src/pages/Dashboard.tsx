import { lazy, Suspense } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Skeleton, PageHeader } from '../components/ui';
import { DashboardHealthProvider } from '../components/dashboard/DashboardHealth';
import { focusRing } from '../components/ui/fieldControl';
import Home from './home/Home';
const Topology = lazy(() => import('./DashboardTopology'));
export default function Dashboard() {
    const [params] = useSearchParams();
    const topology = params.get('view') === 'topology';
    return <DashboardHealthProvider><div className="space-y-4">
        <PageHeader title="Dashboard" description="Calls, agents and the systems behind them."/>
        <nav aria-label="Dashboard views" className="flex gap-1 border-b border-border pb-2">
            {([['Overview','/',!topology],['Live Topology','/?view=topology',topology]] as const).map(([label,to,active])=><Link key={to} to={to} aria-current={active ? 'page' : undefined} className={`rounded-md px-4 py-2 text-sm ${focusRing} ${active ? 'bg-accent font-semibold' : 'text-muted-foreground hover:bg-accent'}`}>{label}</Link>)}
        </nav>
        {topology ? <Suspense fallback={<Skeleton/>}><Topology/></Suspense> : <Home/>}
    </div></DashboardHealthProvider>;
}
