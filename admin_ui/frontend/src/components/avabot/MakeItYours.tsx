import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button, Toggle } from '../ui';
import { notify } from '../ui/notify';
import HelpTooltip from '../ui/HelpTooltip';
import { focusRing } from '../ui/fieldControl';
import { ModelCheck } from '../assistant/ModelCheck';
import { getAssistantStatus, pauseGroups } from '../../api/avaBotOnboarding';

const item = 'inline-flex items-center rounded-md border border-border bg-surface-1 px-3 py-1.5 text-sm hover:bg-surface-2 ' + focusRing;

/** Connected-page checklist: every item opens a place that already exists. */
export default function MakeItYours({onTab, onSetup, groupsPaused}: {
    onTab: (tab: string) => void; onSetup: (step: 1 | 2) => void; groupsPaused?: boolean;
}) {
    const [provider, setProvider] = useState<string | null | undefined>(undefined);
    const [proposals, setProposals] = useState(false);
    const [paused, setPaused] = useState(!!groupsPaused);
    const [pausing, setPausing] = useState(false);
    useEffect(() => { setPaused(!!groupsPaused); }, [groupsPaused]);
    useEffect(() => {
        if (!proposals || provider !== undefined) return;
        getAssistantStatus().then(data => setProvider(data?.enabled && data.provider ? data.provider : null)).catch(() => setProvider(null));
    }, [proposals, provider]);
    async function pause(next: boolean) {
        setPausing(true); setPaused(next);
        try { const data = await pauseGroups(next); setPaused(!!data?.paused); }
        catch { setPaused(!next); notify('error', 'AVA could not change group replies. Try the switch again.'); }
        finally { setPausing(false); }
    }
    return <section aria-label="Make it yours" className="space-y-3 rounded-lg border bg-card p-4">
        <h2 className="text-base font-semibold">Make it yours</h2>
        <div className="flex flex-wrap gap-2">
            <button type="button" className={item} onClick={() => onTab('People')}>Teammates</button>
            <button type="button" className={item} onClick={() => onTab('Channels')}>Add AVA to a group</button>
            <button type="button" className={item} onClick={() => onTab('Alerts')}>Alerts</button>
            <Link className={item} to="/knowledge">Knowledge</Link>
            <button type="button" className={item} aria-expanded={proposals} onClick={() => setProposals(v => !v)}>Proposals check</button>
            <button type="button" className={item} onClick={() => onSetup(2)}>Add another chat app</button>
        </div>
        {proposals && (provider === undefined ? <p role="status" className="text-sm text-muted-foreground">Loading the model…</p>
            : provider ? <ModelCheck provider={provider}/>
            : <p className="text-sm text-muted-foreground">Pick a model for AVA first. <Button size="sm" variant="secondary" onClick={() => onSetup(1)}>Open setup</Button></p>)}
        <div className="flex items-start gap-3 border-t pt-3">
            <Toggle aria-label="Pause group replies" checked={paused} disabled={pausing} onChange={e => void pause(e.target.checked)}/>
            <div><p className="flex items-center gap-1 text-sm font-medium">Pause group replies<HelpTooltip ariaLabel="Help for Pause group replies" content="Takes effect on the next message in every group. Turn off to let AVA answer in groups again."/></p>
                <p className="text-xs text-muted-foreground">AVA stops answering in every group at once. Direct chats are not affected.</p></div>
        </div>
    </section>;
}
