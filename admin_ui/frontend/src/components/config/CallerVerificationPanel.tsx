import { useEffect, useState } from 'react';
import { Select, Toggle } from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { ShieldCheck } from 'lucide-react';

type Method = 'pin' | 'external' | 'either';
type Rules = Record<string, Method>;
type Policy = {
    enabled: boolean;
    default: Method | 'none';
    agents: Rules;
    tools: Rules;
    ttl_seconds: number;
    challenge_seconds: number;
    allow_preference_enrollment: boolean;
};

const defaults: Policy = {
    enabled: false, default: 'none', agents: {}, tools: {},
    ttl_seconds: 300, challenge_seconds: 30, allow_preference_enrollment: false,
};
const field = 'mt-1 block w-full min-w-0';
const options = <>
    <option value="either">PIN or external</option>
    <option value="pin">PIN only</option>
    <option value="external">External only</option>
</>;

function RuleEditor({ kind, names, rules, change }: {
    kind: 'Agent' | 'Tool'; names: string[]; rules: Rules; change: (next: Rules) => void;
}) {
    const [target, setTarget] = useState('');
    const supported = (name: string) => kind === 'Agent' ? /^[a-z0-9_]{1,64}$/.test(name) : /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$/.test(name);
    const available = new Set(names);
    const value = target && Object.prototype.hasOwnProperty.call(rules, target) ? rules[target] : '';
    function update(name: string, method: string) {
        const next = { ...rules };
        if (method) return change({ ...next, [name]: method as Method });
        delete next[name];
        change(next);
    }
    return <div className="min-w-0 space-y-2">
        <div className="flex items-start gap-2">
            <label className="min-w-0 flex-1 font-medium">{kind} restriction
                <Select className={field} value={target} onChange={event => setTarget(event.target.value)}>
                    <option value="">Choose {kind === 'Agent' ? 'an Agent' : 'a tool'}</option>
                    {[...new Set([...names, ...Object.keys(rules), target])].filter(Boolean).sort().map(name =>
                        <option key={name} value={name} disabled={!supported(name)}>
                            {name}{!supported(name) ? ' (unsupported identifier)' : !available.has(name) ? ' (not listed)' : ''}
                        </option>)}
                </Select>
            </label>
            <HelpTooltip content="Select a registered name. Unlisted rules remain saved and will apply if the same name returns." />
        </div>
        <div className="flex items-start gap-2">
            <label className="min-w-0 flex-1">{kind} method
                <Select className={field} disabled={!target} value={value}
                    onChange={event => update(target, event.target.value)}>
                    <option value="">Inherit</option>{options}
                </Select>
            </label>
            <HelpTooltip content="Choose a method to add a restriction. Inherit removes only this restriction." />
        </div>
        {names.some(name => !supported(name)) && <p className="text-muted-foreground">
            {kind === 'Agent' ? 'Agent slugs must use 1–64 lowercase letters, digits or underscores.' : 'Some names are outside the supported tool format.'}
        </p>}
        <ul>{Object.entries(rules).map(([name, method]) =>
            <li className="flex items-center justify-between gap-2 border-b py-2" key={name}>
                <span className="break-all">{name}{!available.has(name) && ' (not listed)'} · {method}</span>
                <button type="button" className="text-primary underline" aria-label={'Remove ' + kind + ' rule for ' + name}
                    onClick={() => update(name, '')}>Remove</button>
            </li>)}</ul>
    </div>;
}

export function CallerVerificationPanel({ value, onChange, tools, disabled }: {
    value?: Partial<Policy>; onChange: (next: Policy) => void; tools: string[]; disabled: boolean;
}) {
    const [open, setOpen] = useState(false);
    const [agents, setAgents] = useState<string[] | null>(null);
    const [failed, setFailed] = useState(false);
    useEffect(() => {
        if (!open) return;
        const controller = new AbortController();
        setFailed(false);
        axios.get('/api/agents', { signal: controller.signal }).then(({ data }) => {
            if (!Array.isArray(data)) throw new Error();
            if (!controller.signal.aborted) setAgents(data.map(agent => agent.slug).filter(Boolean));
        }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
        return () => controller.abort();
    }, [open]);

    const policy = { ...defaults, ...value };
    const update = (patch: Partial<Policy>) => onChange({ ...policy, ...patch });
    const count = Object.keys(policy.agents ?? {}).length + Object.keys(policy.tools ?? {}).length;
    const restricted = count > 0 || policy.default !== 'none';
    const timedField = (key: 'ttl_seconds' | 'challenge_seconds', title: string, presets: number[]) =>
        <div className="flex items-start gap-2">
            <label className="min-w-0 flex-1">{title}
                <Select className={field} value={policy[key]} onChange={event => update({ [key]: Number(event.target.value) })}>
                    {[...new Set([...presets, policy[key]])].sort((a, b) => a - b).map(seconds =>
                        <option key={seconds} value={seconds}>{seconds} seconds</option>)}
                </Select>
            </label>
            <HelpTooltip content="These limits start when verification succeeds or a challenge begins. The verifier may set shorter limits." />
        </div>;

    return <details className="rounded-xl border bg-card" onToggle={event => setOpen(event.currentTarget.open)}>
        <summary className="cursor-pointer px-4 py-3 text-sm font-medium">
            <ShieldCheck aria-hidden className="mx-2 inline h-4 w-4" />Caller verification
            <span className="ml-3 text-xs text-muted-foreground">
                {restricted ? 'Protected actions blocked' : policy.enabled ? 'No restrictions' : 'Off'}
            </span>
        </summary>
        {open && <fieldset disabled={disabled} className="min-w-0 space-y-4 border-t p-4 text-sm">
            <p role="note" className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">
                No live verifier is connected. Protected actions are blocked even with verification off.
                Global and Agent rules also affect hangup, transfers and background tools. Start with individual tools. System Phone has separate operator authorization.
            </p>
            <div className="flex items-start gap-2">
                <label className="flex items-center gap-2">
                    <Toggle role="checkbox" checked={policy.enabled} onChange={event => update({ enabled: event.target.checked })} />
                    Allow verification when connected
                </label>
                <HelpTooltip content="Allow a connected verifier to accept proof. Switching off still denies protected actions." />
            </div>
            <div className="grid gap-4 md:grid-cols-3">
                <div className="flex items-start gap-2">
                    <label className="min-w-0 flex-1">Global requirement
                        <Select className={field} value={policy.default} onChange={event => update({ default: event.target.value as Policy['default'] })}>
                            <option value="none">None</option>{options}
                        </Select>
                    </label>
                    <HelpTooltip content="Applies to Agent calls and their tools. None leaves individual restrictions in effect." />
                </div>
                {timedField('ttl_seconds', 'Verification lifetime', [30, 60, 300, 600, 1800, 3600])}
                {timedField('challenge_seconds', 'Challenge timeout', [10, 15, 30, 60, 120])}
            </div>
            <p className="text-muted-foreground">All matching rules must agree. PIN only and external only together block access.
                Remove a rule to inherit the remaining restrictions. Existing tool permissions still apply.</p>
            <div className="grid gap-4 md:grid-cols-2">
                <RuleEditor kind="Agent" rules={policy.agents ?? {}} names={agents ?? []} change={next => update({ agents: next })} />
                <RuleEditor kind="Tool" rules={policy.tools ?? {}} names={tools} change={next => update({ tools: next })} />
            </div>
            {failed && <p role="alert">Agent list unavailable. Reopen this panel to retry. Saved restrictions remain in effect.</p>}
            {!tools.length && <p>Tool catalog unavailable or empty. Saved rules are still listed.</p>}
            <div className="flex items-start gap-2">
                <label className="flex items-center gap-2">
                    <Toggle role="checkbox" checked={policy.allow_preference_enrollment} disabled={!policy.enabled}
                        onChange={event => update({ allow_preference_enrollment: event.target.checked })} />
                    Allow callers to enroll preferences with consent when verification is connected
                </label>
                <HelpTooltip content="Only for caller-approved preferences. Enrolling requires a separate private confirmation and grants no access." />
            </div>
            <p className="text-muted-foreground">Enrollment cannot grant account access. Save and apply to affect new calls only.</p>
        </fieldset>}
    </details>;
}
