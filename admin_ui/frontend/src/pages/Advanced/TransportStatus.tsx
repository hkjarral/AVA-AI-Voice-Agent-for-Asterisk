import HelpTooltip from '../../components/ui/HelpTooltip';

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
export function TransportStatusCards({ status }: { status: TransportStatus | null }) {
    if (!status) return <p role="status" className="text-sm text-muted-foreground">Transport status unavailable</p>;
    const { saved, running, modules } = status;
    const cards = [
        { title: 'Transport (saved vs running)', help: 'Which transport is saved and which one the running engine uses.', body: <>
            <p>Saved: {transportName(saved.transport)} · Running: {transportName(running?.transport)}</p>
            <p>Listener {running?.listener_bound === true ? 'bound' : running?.listener_bound === false ? 'not bound' : 'unknown'} · {running?.listener || 'Unknown'}</p>
            <p>Saved listener: {saved.listener || 'Unknown'}</p>
            <p>Control format: saved {saved.control_format || 'Not applicable'} · running {running?.control_format || 'Unknown'}</p>
            <p>Output pacing: saved {saved.output_pacing || 'Not applicable'} · running {running?.output_pacing || 'Unknown'}</p>
        </> },
        { title: 'Asterisk (version gate)', help: 'The Asterisk version the engine sees, and whether it meets the media WebSocket minimum.', body: <>
            <p>{status.asterisk.version || 'Unknown'} · version gate {status.asterisk.media_ws_gate}</p><p>From the engine’s ARI connection.</p>
        </> },
        { title: 'PBX modules (saved-selection probe)', help: 'Asterisk modules this transport needs, checked against the saved choice.', body: <>
            <p>{modules ? modules.probe === 'not_applicable' ? 'Not applicable' : `${modules.found.length} of ${modules.required.length} required modules found` : 'Not probed'}</p>
            {modules && <p>{modules.required.join(', ')}</p>}
            <p>Guidance only; the running engine uses its own inventory.</p>
        </> },
        { title: 'Secret & TLS', help: 'Whether the media password is saved in .env and whether TLS is on.', body: <>
            <p>{status.secret.env_var ? status.secret.present_in_saved_env ? 'Present in saved .env' : 'Missing from saved .env' : 'Secret not required'}</p>
            <p>{status.secret.env_var}</p><p>TLS {status.tls_enabled ? 'on' : 'off'}</p>
            <p>Presence in .env does not prove the running engine loaded it.</p>
        </> },
    ];
    return <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4" aria-label="Transport status">{cards.map(card => <section key={card.title} className="rounded-lg border bg-card p-4 text-sm">
        <h2 className="mb-3 flex items-center gap-2 font-medium">{card.title}<HelpTooltip content={card.help} ariaLabel={`${card.title} help`}/></h2>
        <div className="space-y-2 text-muted-foreground">{card.body}</div>
    </section>)}</div>;
}
