import type { ReactNode } from 'react';
import { StatusBadge, type BadgeTone } from '../../components/ui/StatusBadge';
import { Figure, SummaryCard } from '../../components/ui/SummaryCard';

type TransportState = { transport: string; listener: string | null; control_format: string | null; output_pacing: string | null };
export type TransportStatus = {
    saved: TransportState;
    running: (TransportState & { listener_bound: boolean | null }) | null;
    saved_matches_running: boolean | null;
    differences: { field: string; saved: string | null; running: string | null }[];
    asterisk: { version: string | null; media_ws_gate: string };
    modules: { required: string[]; found: string[]; probe: string } | null;
    secret: { env_var: string | null; present_in_saved_env: boolean };
    tls_enabled: boolean;
};
const transportName = (value?: string | null) => value === 'websocket' ? 'WebSocket' : value === 'audiosocket' ? 'AudioSocket' : value === 'externalmedia' ? 'External Media (RTP)' : 'Unknown';
const gateTone = (gate: string): BadgeTone => gate === 'passed' ? 'completed' : gate === 'failed' ? 'failed' : 'neutral';
const pills = (children: ReactNode) => <div className="mt-3 flex flex-wrap gap-1.5">{children}</div>;

export function TransportStatusCards({ status }: { status: TransportStatus | null }) {
    if (!status) return <p role="status" className="text-sm text-muted-foreground">Transport status unavailable</p>;
    const { saved, running, modules } = status;
    const bound = running?.listener_bound === true ? 'bound' : running?.listener_bound === false ? 'not bound' : 'unknown';
    const secret = status.secret.env_var ? status.secret.present_in_saved_env ? 'Present' : 'Missing' : 'Not required';
    return <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4" aria-label="Transport status">
        <SummaryCard title="Transport" meta="Saved vs running" className="min-h-0"
            footnote={`Output pacing: saved ${saved.output_pacing || 'Not applicable'} · running ${running?.output_pacing || 'Unknown'}`}>
            <div className="mt-3 flex flex-wrap gap-6">
                <Figure size="sm" value={transportName(saved.transport)} caption="Saved"/>
                <Figure size="sm" value={transportName(running?.transport)} caption="Running"/>
            </div>
            {pills(<>
                <StatusBadge>{`Listener ${bound} · ${running?.listener || 'Unknown'}`}</StatusBadge>
                {saved.listener !== (running?.listener ?? null) && <StatusBadge>{`Saved listener ${saved.listener || 'Unknown'}`}</StatusBadge>}
                <StatusBadge>{`Controls ${saved.control_format || 'Not applicable'} → ${running?.control_format || 'Unknown'}`}</StatusBadge>
            </>)}
        </SummaryCard>
        <SummaryCard title="Asterisk" meta="Version gate" className="min-h-0" footnote="From the engine’s ARI connection.">
            <Figure size="sm" className="mt-3" value={status.asterisk.version || 'Unknown'} caption="Running"/>
            {pills(<StatusBadge tone={gateTone(status.asterisk.media_ws_gate)}>{`Version gate ${status.asterisk.media_ws_gate}`}</StatusBadge>)}
        </SummaryCard>
        <SummaryCard title="PBX modules" meta="Saved-selection probe" className="min-h-0" footnote="Guidance only; the running engine uses its own inventory.">
            <Figure size="sm" className="mt-3" value={modules ? modules.probe === 'not_applicable' ? 'Not applicable' : `${modules.found.length} / ${modules.required.length}` : 'Not probed'}
                caption={modules && modules.probe !== 'not_applicable' ? 'Required modules found' : 'Modules'}/>
            {modules && modules.required.length > 0 && pills(modules.required.map(name =>
                <StatusBadge key={name} tone={modules.found.includes(name) ? 'neutral' : 'failed'}>{name}</StatusBadge>))}
        </SummaryCard>
        <SummaryCard title="Secret & TLS" meta="Authentication" className="min-h-0" footnote="Presence in .env does not prove the running engine loaded it.">
            <div className="mt-3 flex flex-wrap gap-6">
                <Figure size="sm" value={secret} caption="Secret in saved .env"/>
                <Figure size="sm" value={status.tls_enabled ? 'On' : 'Off'} caption={`TLS (${status.tls_enabled ? 'wss' : 'ws'})`}/>
            </div>
            {status.secret.env_var && pills(<StatusBadge>{status.secret.env_var}</StatusBadge>)}
        </SummaryCard>
    </div>;
}
