import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import {Check} from 'lucide-react';
import { Link } from 'react-router-dom';
import { canVisitPage } from '../../auth/pageAccess';
import type { NavAccess } from '../../components/layout/nav';
import { Button, Card } from '../../components/ui';
import type { Checklist } from './types';

type Props = {
    forceVisible?: boolean;
    readOnly?: boolean;
    value: Checklist['whats_new'];
    access: NavAccess;
    named: boolean;
    busy: boolean;
    dismiss: () => void;
    acknowledgeAgents: () => void;
};

/** Show only server-reported pending tasks the current account can act on. */
export default function WhatsNewCard({ value, access, named, busy, dismiss, acknowledgeAgents, forceVisible = false, readOnly = false }: Props) {
    const {confirm} = useConfirmDialog();
    async function hide() {
        if (busy || !access.isAdmin) return;
        if (await confirm({title:'Hide for all administrators',description:"Hidden for every administrator; reachable again from Setup → What's new. Hiding this card does not confirm that these tasks are complete.",confirmText:'Hide for everyone'})) dismiss();
    }
    if (value?.available !== true || (!forceVisible && value.dismissed !== false)) return null;
    const complete=value.pending?.agents===false&&value.pending.asterisk===false&&value.pending.chat===false;
    const agents = (forceVisible || value.pending?.agents === true || complete) && canVisitPage('/agents', access);
    const asterisk = (forceVisible || value.pending?.asterisk === true || complete) && canVisitPage('/asterisk', access);
    const chat = (forceVisible || value.pending?.chat === true || complete) && named && canVisitPage('/my-chat', access);
    if (!agents && !asterisk && !chat) return null;
    return <Card title={complete?"What's new in 8.0 · all done":"What's new in 8.0"} actions={access.isAdmin && (
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void hide()}>Hide for all administrators</Button>
    )}>
        <div className="min-w-0 space-y-3 break-words">
            {complete&&<p className="text-sm">Every item on this list is complete. Hide it when you are ready; it stays available under Setup → What's new.</p>}
            <ol aria-label="8.0 review checklist" className="list-decimal space-y-4 pl-6 marker:font-semibold">
                {agents && <li>
                    {(complete || (forceVisible && value.pending?.agents === false))&&<Check aria-label="Complete" className="mr-1 inline h-4 w-4 text-success"/>}<Link className="font-medium text-brand-text underline" to="/agents">Review your agents</Link>
                    <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                        <li>Open Agents. Review each agent&apos;s provider, prompt, greeting and tools.</li>
                        <li>Check the active and default choices. Resolve unexpected settings before taking calls.</li>
                    </ol>
                    {access.isAdmin && !readOnly && !complete && <Button size="sm" variant="secondary" disabled={busy}
                        onClick={acknowledgeAgents}>I have reviewed the agent settings</Button>}
                </li>}
                {asterisk && <li>
                    {(complete || (forceVisible && value.pending?.asterisk === false))&&<Check aria-label="Complete" className="mr-1 inline h-4 w-4 text-success"/>}<Link className="font-medium text-brand-text underline" to="/asterisk">Check Asterisk readiness</Link>
                    <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                        <li>Open Asterisk. Run the connection and setup checks offered to your account.</li>
                        <li>Follow any repair steps, then complete the handset check with an administrator before taking calls.</li>
                    </ol>
                </li>}
                {chat && <li>
                    {(complete || (forceVisible && value.pending?.chat === false))&&<Check aria-label="Complete" className="mr-1 inline h-4 w-4 text-success"/>}<Link className="font-medium text-brand-text underline" to="/my-chat">Link your own chat</Link>
                    <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                        <li>Open My Chat. Choose a service and follow its private linking steps.</li>
                        <li>Return and check that your own account appears.</li>
                    </ol>
                </li>}
            </ol>
            <p className="text-xs text-muted-foreground">Hiding this card applies to all administrators. It does not confirm that these tasks are complete.</p>
        </div>
    </Card>;
}
