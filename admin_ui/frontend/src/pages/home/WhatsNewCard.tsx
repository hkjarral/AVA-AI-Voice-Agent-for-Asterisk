import { Link } from 'react-router-dom';
import { canVisitPage } from '../../auth/pageAccess';
import type { NavAccess } from '../../components/layout/nav';
import { Button, Card } from '../../components/ui';
import type { Checklist } from './types';

type Props = {
    value: Checklist['whats_new'];
    access: NavAccess;
    named: boolean;
    busy: boolean;
    dismiss: () => void;
    acknowledgeAgents: () => void;
};

/** Show only server-reported pending tasks the current account can act on. */
export default function WhatsNewCard({ value, access, named, busy, dismiss, acknowledgeAgents }: Props) {
    if (value?.available !== true || value.dismissed !== false) return null;
    const agents = value.pending?.agents === true && canVisitPage('/agents', access);
    const asterisk = value.pending?.asterisk === true && canVisitPage('/asterisk', access);
    const chat = value.pending?.chat === true && named && canVisitPage('/my-chat', access);
    if (!agents && !asterisk && !chat) return null;
    return <Card title="What's new in 8.0" actions={access.isAdmin && (
        <Button size="sm" variant="ghost" disabled={busy} onClick={dismiss}>Hide for all administrators</Button>
    )}>
        <div className="min-w-0 space-y-3 break-words">
            <ol aria-label="8.0 review checklist" className="list-decimal space-y-4 pl-6 marker:font-semibold">
                {agents && <li>
                    <Link className="font-medium text-brand-text underline" to="/agents">Review your agents</Link>
                    <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                        <li>Open Agents. Review each agent&apos;s provider, prompt, greeting and tools.</li>
                        <li>Check the active and default choices. Resolve unexpected settings before taking calls.</li>
                    </ol>
                    {access.isAdmin && <Button size="sm" variant="secondary" disabled={busy}
                        onClick={acknowledgeAgents}>I have reviewed the agent settings</Button>}
                </li>}
                {asterisk && <li>
                    <Link className="font-medium text-brand-text underline" to="/asterisk">Check Asterisk readiness</Link>
                    <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                        <li>Open Asterisk. Run the connection and setup checks offered to your account.</li>
                        <li>Follow any repair steps, then complete the handset check with an administrator before taking calls.</li>
                    </ol>
                </li>}
                {chat && <li>
                    <Link className="font-medium text-brand-text underline" to="/my-chat">Link your own chat</Link>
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
