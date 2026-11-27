import axios from 'axios';
import { Link } from 'react-router-dom';
import DashboardCard from '../../components/dashboard/DashboardCard';
import { useAuth } from '../../auth/AuthContext';
import { useQuery } from '../../lib/query';
import type { BotStatus } from '../../components/avabot/BotSetup';
export function AvaBotSummary() {
    const { user, isAdmin } = useAuth();
    const allowed = user?.is_recovery === false && isAdmin;
    const query = useQuery<BotStatus>('home/bot', async () => {
        try {
            const {data} = await axios.get('/api/chat/bot', {timeout:10_000});
            if (typeof data?.channel_state !== 'string' || typeof data?.enabled !== 'boolean') throw new Error('Bot status unavailable');
            return data;
        } catch (error) {
            if ((error as {response?:{status:number}})?.response?.status === 403) throw new Error('Bot status forbidden');
            throw error;
        }
    },
        {enabled:allowed, staleMs:15_000});
    const status = query.data;
    const unavailable = query.error || !status;
    return <DashboardCard title="AVA Bot" description="Optional chat service">
        {!allowed ? <p className="text-sm">Bot status requires an authorized named session.</p> : unavailable ? <p className="text-sm">{query.loading ? 'Loading bot status…' : query.error instanceof Error && query.error.message === 'Bot status forbidden' ? 'Bot status forbidden for this account' : 'Bot status unavailable'}</p> : <>
            <p className="text-sm font-medium">{!status.enabled ? 'Not enabled' : status.channel_state.replace(/_/g,' ')}</p>
            <p className="mt-2 text-xs text-muted-foreground">License: {status.license_state?.replace(/_/g,' ') || 'Unavailable'}</p>
            {status.channel_state === 'offline' && <p className="mt-2 text-sm">The service has not reported recently. Review its connection.</p>}
        </>}
        {allowed && <Link to="/ava-bot" className="mt-auto inline-flex min-h-11 items-center text-sm text-brand-text underline">Review channels and requests</Link>}
    </DashboardCard>;
}
