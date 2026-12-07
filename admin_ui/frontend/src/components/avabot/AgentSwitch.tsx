import { useEffect, useState } from 'react';
import { Toggle } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import { getAgentSwitch, saveAgentSwitch } from '../../api/avaBotOnboarding';

/** operator_assistant.agent.enabled: off by default; hidden when it cannot be read (not an administrator). */
export default function AgentSwitch() {
    const [enabled, setEnabled] = useState<boolean | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    useEffect(() => {
        let live = true;
        getAgentSwitch().then(data => { if (live && typeof data?.enabled === 'boolean') setEnabled(data.enabled); }).catch(() => undefined);
        return () => { live = false; };
    }, []);
    if (enabled === null) return null;
    async function change(next: boolean) {
        setBusy(true); setError('');
        try { setEnabled((await saveAgentSwitch(next)).enabled); }
        catch { setError('AVA could not save this switch. Reload and try again.'); }
        finally { setBusy(false); }
    }
    return <div className="flex items-start gap-3 rounded-lg border bg-surface-1 p-3" data-tool-row="AVA agent">
        <Toggle aria-label="Use the AVA agent" checked={enabled} disabled={busy} onChange={event => void change(event.target.checked)}/>
        <div>
            <p className="flex items-center gap-1 text-sm font-medium">AVA agent<HelpTooltip ariaLabel="About the AVA agent switch"
                content="Off by default. When it is off, or the agent is not installed or not healthy, AVA answers chat itself. Voice calls are never affected."/></p>
            <p className="text-sm text-muted-foreground">Use the AVA agent for chat answers when it is installed and healthy.</p>
            {error && <p role="alert" className="text-xs text-danger">{error}</p>}
        </div>
    </div>;
}
