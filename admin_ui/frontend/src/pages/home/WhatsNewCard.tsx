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
};

/** Installation help has no personal completion flags or upgrade-success claim. */
export default function WhatsNewCard({ value, access, named, busy, dismiss }: Props) {
    if (value?.available !== true || value.dismissed !== false) return null;
    const agents = canVisitPage('/agents', access);
    const asterisk = canVisitPage('/asterisk', access);
    const chat = named && canVisitPage('/my-chat', access);
    return <Card title="What's new in 8.0" actions={access.isAdmin && (
        <Button size="sm" variant="ghost" disabled={busy} onClick={dismiss}>Dismiss what&apos;s new</Button>
    )}>
        <div className="min-w-0 space-y-3 break-words">
            <ol aria-label="8.0 review checklist" className="list-decimal space-y-4 pl-6 marker:font-semibold">
                <li>
                    {agents ? <>
                        <Link className="font-medium text-brand-text underline" to="/agents">Review your agents</Link>
                        <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                            <li>Open Agents. Review each agent&apos;s provider, prompt, greeting and tools.</li>
                            <li>Check the active and default choices. Resolve unexpected settings before taking calls.</li>
                        </ol>
                    </> : <>
                        <span className="font-medium">Review your agents</span>
                        <p className="mt-1 text-sm">Ask your installation administrator to review the agent settings and active/default choices.</p>
                    </>}
                </li>
                <li>
                    {asterisk ? <>
                        <Link className="font-medium text-brand-text underline" to="/asterisk">Check Asterisk readiness</Link>
                        <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                            <li>Open Asterisk. Run the connection and setup checks offered to your account.</li>
                            <li>Follow any repair steps, then complete the handset check with an administrator before taking calls.</li>
                        </ol>
                    </> : <>
                        <span className="font-medium">Check Asterisk readiness</span>
                        <p className="mt-1 text-sm">Ask your installation administrator to run the Asterisk checks and confirm the result.</p>
                    </>}
                </li>
                <li>
                    {chat ? <>
                        <Link className="font-medium text-brand-text underline" to="/my-chat">Link your own chat</Link>
                        <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm">
                            <li>Open My Chat. Choose a service and follow its private linking steps.</li>
                            <li>Return and check that your own account appears.</li>
                        </ol>
                    </> : <>
                        <span className="font-medium">Link your own chat</span>
                        <p className="mt-1 text-sm">Sign in with your own named account to link a chat. Ask your installation administrator if you need an account.</p>
                    </>}
                </li>
            </ol>
            <p className="text-xs text-muted-foreground">Dismissal hides this card for the installation.</p>
        </div>
    </Card>;
}
