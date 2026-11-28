import { lazy, Suspense } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Skeleton, PageHeader } from '../components/ui';
import {useDashboardHealth} from '../components/dashboard/DashboardHealth';
import { DashboardHealthProvider } from '../components/dashboard/DashboardHealth';
import { focusRing } from '../components/ui/fieldControl';
import Home from './home/Home';
const Topology = lazy(() => import('./DashboardTopology'));
function DashboardHeader(){
 const live=useDashboardHealth();
 const required=['ai_engine','asterisk','directories'].map(name=>live.snapshot?.components[name]);
 const verified=!live.isStale&&required.every(component=>component?.freshness==='fresh');
 const ready=verified&&required.every(component=>component?.state==='ready');
 const times=required.map(component=>Date.parse(component?.updated_at??'')).filter(Number.isFinite);
 const age=times.length===3?Math.max(0,Math.floor((Date.now()-Math.min(...times))/1000)):null;
 return <PageHeader title="Dashboard" description="Calls, agents and the systems behind them." readiness={{label:ready?'Ready to take calls':verified?'System needs attention':'Readiness not verified',ready:verified?ready:undefined,facts:age===null?['Sample not checked']:[`Sample checked ${age}s ago`],help:'Readiness uses fresh Engine, Asterisk and audio-directory checks. It does not replace an end-to-end test call.'}} actions={<Link className="inline-flex min-h-11 items-center text-sm text-brand-text underline" to="/asterisk">View checks</Link>}/>;
}
export default function Dashboard() {
    const [params] = useSearchParams();
    const topology = params.get('view') === 'topology';
    return <DashboardHealthProvider><div className="space-y-4">
        <DashboardHeader/>
        <nav aria-label="Dashboard views" className="flex gap-1 border-b border-border pb-2">
            {([['Overview','/',!topology],['Live Topology','/?view=topology',topology]] as const).map(([label,to,active])=><Link key={to} to={to} aria-current={active ? 'page' : undefined} className={`rounded-md px-4 py-2 text-sm ${focusRing} ${active ? 'bg-accent font-semibold' : 'text-muted-foreground hover:bg-accent'}`}>{label}</Link>)}
        </nav>
        {topology ? <Suspense fallback={<Skeleton/>}><Topology/></Suspense> : <Home/>}
    </div></DashboardHealthProvider>;
}
