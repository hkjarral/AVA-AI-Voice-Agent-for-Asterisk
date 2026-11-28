import HelpTooltip from '../../components/ui/HelpTooltip';
export type VADResolvedStatus = {
    transport: string; vad_mode: string;
    vad_resolved: {engine:string;kind:string;resolves_to:string}[];
    barge_in_resolved: {engine:string;kind:string;handling:string;fallback_after_ms:number|null}[];
    inactivity_overrides: {count:number;total_agents:number;agents:string[]}|null;
};
export function VADResolvedTable({status, bargeIn=false}: {status:VADResolvedStatus|null;bargeIn?:boolean}) {
    const title=bargeIn?'How interruptions are handled':'Saved VAD resolution';
    return <div className="space-y-2 text-sm"><h3 className="flex items-center gap-2 font-medium">{title}<HelpTooltip content={bargeIn?'Who stops AVA when the caller interrupts: the provider, or the engine with these settings.':'What Auto means for each engine you have set up.'}/></h3>
        <p className="text-xs text-muted-foreground">Resolved from saved settings; save changes to refresh.</p>
        {!status?<p>Resolved settings unavailable.</p>:<table aria-label={title} className="w-full text-left"><thead><tr><th className="py-2">Engine</th><th className="py-2">Type</th><th className="py-2">{bargeIn?'Interruption handling':'Detection'}</th></tr></thead><tbody>
            {(bargeIn?status.barge_in_resolved:status.vad_resolved).map(row=><tr key={`${row.kind}:${row.engine}`} className="border-t"><td className="py-2">{row.engine}</td><td>{row.kind==='pipeline'?'Pipeline':'Full agent'}</td><td>{'handling' in row ? row.handling==='provider'?'Provider handles':row.handling==='provider_with_engine_fallback'?`Provider with engine fallback after ${row.fallback_after_ms} ms`:'Engine barge-in with these settings':row.resolves_to==='provider_vad'?'Provider VAD':'Local VAD'}</td></tr>)}
        </tbody></table>}
    </div>;
}
