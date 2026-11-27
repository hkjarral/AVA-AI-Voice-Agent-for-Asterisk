import { Link } from 'react-router-dom';
import { Card, DataTable, Pill } from '../../components/ui';
import type { OverviewCall } from './types';
const outcomeBadges = {
    completed: {label: 'Completed', tone: 'success'},
    transferred: {label: 'Transferred', tone: 'info'},
    abandoned: {label: 'Abandoned', tone: 'brand'},
    no_response: {label: 'No response', tone: 'neutral'},
    failed: {label: 'Failed', tone: 'danger'},
    unknown: {label: 'Unknown', tone: 'neutral'},
} as const;
function OutcomeBadge({outcome}: {outcome: string}) {
    const badge = outcomeBadges[outcome as keyof typeof outcomeBadges] ?? outcomeBadges.unknown;
    return <Pill tone={badge.tone}>{badge.label}</Pill>;
}

export function RecentCallsCard({ calls, unavailable = false, canContent = false, loading = false, forbidden = false }: { calls: OverviewCall[]; loading?: boolean; forbidden?: boolean; unavailable?: boolean; canContent?: boolean }) {
    return <Card title="Latest calls" actions={<Link className="text-sm text-brand-text underline" to="/history">Call history</Link>}>
        {loading ? <p role="status" className="text-sm text-muted-foreground">Loading recent calls…</p> : forbidden ? <p className="text-sm text-muted-foreground">You do not have access to recent calls.</p> : unavailable ? <p className="text-sm text-muted-foreground">Recent calls unavailable.</p> : <DataTable rows={calls.slice(0,5)} rowKey={r=>r.record_id || `${r.start_time}-${r.agent_name}`}
            caption="Five most recent recorded calls · last 24 hours" empty="No recorded calls."
            columns={[
                {key:'start',header:'Started',render:r=>r.start_time ? <time dateTime={r.start_time}>{new Date(r.start_time).toLocaleTimeString(undefined,{timeZoneName:'short'})}</time> : 'Unknown'},
                {key:'caller',header:'Caller',render:r=>r.caller_label || 'Unknown caller'},
                {key:'agent',header:'Agent',render:r=>r.agent_name},
                {key:'duration',header:'Duration',render:r=>r.duration_seconds == null ? 'Unavailable' : `${Math.floor(Math.round(r.duration_seconds)/60)}m ${Math.round(r.duration_seconds)%60}s`},
                {key:'outcome',header:'Outcome',render:r=><OutcomeBadge outcome={r.outcome}/>},
                {key:'details',header:'Details',render:r=>r.record_id ? <div className="flex gap-3"><Link className="text-brand-text underline" to={'/history?id='+encodeURIComponent(r.record_id)}>Details</Link>{canContent && r.has_transcript === true && <Link className="text-brand-text underline" aria-label="Transcript in call details" to={'/history?id='+encodeURIComponent(r.record_id)}>Transcript</Link>}</div> : 'Unavailable'},
            ]}/>}</Card>;
}
