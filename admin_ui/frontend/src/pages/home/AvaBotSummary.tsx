import axios from 'axios';
import { Link } from 'react-router-dom';
import DashboardCard from '../../components/dashboard/DashboardCard';
import { useAuth } from '../../auth/AuthContext';
import { useQuery } from '../../lib/query';
import type { BotStatus } from '../../components/avabot/BotSetup';

const states: Record<string, {title:string; guidance:string}> = {
    ready:{title:'Connected',guidance:'Open your linked chat to talk to AVA.'},
    connecting:{title:'Connecting',guidance:'Wait a moment, then check the connection in AVA Bot.'},
    reconnecting:{title:'Reconnecting',guidance:'AVA Bot is restoring its chat connection.'},
    stopped:{title:'Stopped',guidance:'Open AVA Bot to check setup and start the service.'},
    degraded:{title:'Connection needs attention',guidance:'Open AVA Bot to review the connection issue.'},
    offline:{title:'Offline',guidance:'The service has not checked in recently. Open AVA Bot to check its connection.'},
    version_mismatch:{title:'Update needed',guidance:'Update Core and AVA Bot to compatible versions.'},
};
/** No installation on any channel yet. */
const notConnected = (status:BotStatus) => status.installation_epoch === null
    && (['slack','whatsapp'] as const).every(channel=>status.channels?.[channel]?.installation_epoch == null);
const licenses: Record<string,string> = {idle:'Not activated',trial:'Trial active',licensed:'Active',grace:'Extension needed',lapsed:'Expired'};
function connection(status:BotStatus) {
    if(status.removal==='kept')return {title:'Not installed, data kept',guidance:'Open AVA Bot to reinstall with the retained links and settings.'};
    if(status.removal==='removing')return {title:'Removing',guidance:'Open AVA Bot to check removal.'};
    if(status.license_state==='lapsed')return {title:'Licence expired, data kept',guidance:'Open AVA Bot to Remove or Enter a key.'};
    if(notConnected(status)) return {title:'Put AVA in your chat app',guidance:'Link your account to ask about calls in your chat app.'};
    if(!status.enabled) return {title:'Turned off',guidance:'Open AVA Bot to enable a chat channel.'};
    return states[status.channel_state] ?? {title:'Status unknown',guidance:'Open AVA Bot to check its current status.'};
}
export function AvaBotSummary() {
    const { user, isAdmin, capabilities } = useAuth();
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
    }, {enabled:allowed, staleMs:15_000});
    const status = query.error ? undefined : query.data;
    const description = status ? connection(status) : null;
    return <DashboardCard title="AVA Bot" description="Chat connections and requests">
        {!allowed ? <p className="text-sm">{isAdmin ? 'Sign in with a personal administrator account to view Bot setup.' : 'Bot setup is available to administrators.'}</p> : !status ? <p className="text-sm">{query.loading ? 'Loading Bot status…' : query.error instanceof Error && query.error.message === 'Bot status forbidden' ? 'You do not have access to Bot status.' : 'Could not load Bot status. Open AVA Bot to check its connection.'}</p> : <>
            <p className="text-sm font-medium">{description?.title}</p>
            <p className="mt-2 text-sm">{description?.guidance}</p>
            <p className="mt-2 text-xs text-muted-foreground">License: {licenses[status.license_state ?? ''] ?? 'Could not check license'}</p>
            {status.license_state === 'lapsed' && <p className="mt-2 text-sm">Open AVA Bot to renew its license.</p>}
            {status.license_state === 'grace' && <p className="mt-2 text-sm">Request a license extension in AVA Bot to keep chat available.</p>}
        </>}
        {allowed && capabilities.includes('config.approve') && <p className="mt-2 text-sm">Approval requests arrive in your linked chat. Answer them there.</p>}
        {allowed && <Link to="/ava-bot" className="mt-auto inline-flex min-h-11 items-center text-sm text-brand-text underline">{status && notConnected(status) ? <>Set up AVA Bot<span aria-hidden="true">&nbsp;→</span></> : 'Open AVA Bot'}</Link>}
    </DashboardCard>;
}
