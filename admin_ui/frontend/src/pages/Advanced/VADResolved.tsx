export type VADResolvedStatus = {
    transport: string; vad_mode: string;
    vad_resolved: {engine:string;kind:string;resolves_to:string}[];
    barge_in_resolved: {engine:string;kind:string;handling:string;fallback_after_ms:number|null}[];
    inactivity_overrides: {count:number;total_agents:number;agents:string[]}|null;
};
type Row = {engine:string;kind:string;outcome:string};
const vadOutcome = (resolves_to:string) => resolves_to==='provider_vad'?'Provider VAD':'Local VAD';
const bargeOutcome = (row:VADResolvedStatus['barge_in_resolved'][number]) => row.handling==='provider'?'Provider handles interruptions'
    :row.handling==='provider_with_engine_fallback'?`Provider, engine fallback after ${row.fallback_after_ms} ms`:'Engine barge-in with these settings';
const kindLabel = (kind:string) => kind==='pipeline'?'Pipeline':'Full agent';

/** Compact grouped lines ("google_live · deepgram → Provider VAD"), with the per-engine table behind "Show per engine". */
export function VADResolvedTable({status, bargeIn=false}: {status:VADResolvedStatus|null;bargeIn?:boolean}) {
    const title=bargeIn?'How interruptions are handled':'Auto resolves to';
    if (!status) return <div className="space-y-1 text-sm"><h3 className="text-xs font-medium text-muted-foreground">{title}</h3><p>Resolved settings unavailable.</p></div>;
    const rows:Row[]=bargeIn
        ? status.barge_in_resolved.map(row=>({engine:row.engine,kind:row.kind,outcome:bargeOutcome(row)}))
        : status.vad_resolved.map(row=>({engine:row.engine,kind:row.kind,outcome:vadOutcome(row.resolves_to)}));
    const groups=new Map<string,Row[]>();
    for (const row of rows) groups.set(`${row.outcome}|${row.kind}`,[...(groups.get(`${row.outcome}|${row.kind}`)??[]),row]);
    return <div className="space-y-1 text-xs">
        <h3 className="flex justify-between gap-2 font-medium text-muted-foreground"><span>{title}</span><span className="font-normal">Saved settings · save to refresh</span></h3>
        <ul aria-label={title} className="divide-y divide-border rounded-lg border border-border">
            {[...groups.values()].map(group=><li key={group[0].outcome+group[0].kind} className="flex flex-wrap justify-between gap-2 px-3 py-1.5">
                <span className="min-w-0">{group.map(row=>row.engine).join(' · ')} <span className="text-muted-foreground">({kindLabel(group[0].kind).toLowerCase()})</span></span>
                <span className="font-medium">{group[0].outcome}</span>
            </li>)}
        </ul>
        <details>
            <summary className="cursor-pointer text-muted-foreground">Show per engine</summary>
            <table aria-label={`${title} per engine`} className="mt-1 w-full text-left text-sm"><thead><tr>
                {['Engine','Type',bargeIn?'Interruption handling':'Detection'].map(header=><th key={header} scope="col" className="py-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground">{header}</th>)}
            </tr></thead><tbody>
                {rows.map(row=><tr key={`${row.kind}:${row.engine}`} className="border-t"><td className="py-1.5">{row.engine}</td><td>{kindLabel(row.kind)}</td><td>{row.outcome}</td></tr>)}
            </tbody></table>
        </details>
    </div>;
}
