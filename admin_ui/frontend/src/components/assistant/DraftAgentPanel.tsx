import HelpTooltip from '../ui/HelpTooltip';
import { Card, Field, Select, TextArea, TextInput, Toggle } from '../ui';
import { advanced, type Draft, type Engine } from './agentDraft';
import { creationEffect, type Proposal } from './proposalReview';
type Props = {
    draft: Draft;
    engines: Engine[];
    tools: string[];
    proposal: Proposal | null;
    disabled: boolean;
    onChange: (d: Draft) => void;
    onBlur: () => void;
    children: React.ReactNode;
};
export default function DraftAgentPanel({
    draft: d,
    engines,
    tools,
    proposal,
    disabled,
    onChange,
    onBlur,
    children,
}: Props) {
    const reason = (key: string) => proposal?.reasons[key];
    const update = <K extends keyof Draft>(key: K, value: Draft[K]) => onChange({ ...d, [key]: value });
    return (
        <Card title="Agent draft">
            {proposal?.changes.filter(c => creationEffect(c)).map(c => (
                <p key={c.path} className="mb-2">{creationEffect(c)}</p>
            ))}
            <fieldset disabled={disabled} className="space-y-4" onBlur={onBlur}>
                <Field label="Display name" hint={reason('display_name')} help="Name shown for this agent in AVA.">
                    <TextInput
                        value={d.display_name}
                        maxLength={128}
                        onChange={e => update('display_name', e.target.value)}
                    />
                </Field>
                <Field label="Engine" hint={reason('extra_json.pipeline') || reason('provider')} help="Choose the provider or pipeline this agent uses.">
                    <Select value={d.engine} onChange={e => update('engine', e.target.value)}>
                        <option value="">Choose an engine</option>
                        {d.engine && !engines.some(e => e.name === d.engine) && (
                            <option value={d.engine}>{d.engine} (unavailable)</option>
                        )}
                        {engines.map(e => (
                            <option key={e.name} value={e.name}>
                                {e.name} · {e.kind}
                            </option>
                        ))}
                    </Select>
                </Field>
                <Field label="Voice" hint={reason('voice')} help="Voice used for this agent when the selected engine supports it.">
                    <TextInput value={d.voice} onChange={e => update('voice', e.target.value)} />
                </Field>
                <Field label="Greeting" hint={reason('greeting')} help="The first message this agent says to the caller.">
                    <TextArea
                        rows={2}
                        value={d.greeting}
                        onChange={e => update('greeting', e.target.value)}
                    />
                </Field>
                <Field label="Instructions" hint={reason('prompt')} help="Instructions that guide this agent during calls.">
                    <TextArea rows={4} value={d.prompt} onChange={e => update('prompt', e.target.value)} />
                </Field>
                <fieldset>
                    <legend className="text-sm font-medium">Tools</legend>
                    {reason('tools_json') && (
                        <p className="text-xs text-muted-foreground">{reason('tools_json')}</p>
                    )}
                    {[...new Set([...tools, ...d.tools])].length === 0 && (
                        <p className="text-sm text-muted-foreground">No configured tools available.</p>
                    )}
                    <div className="flex flex-wrap gap-2">
                        {[...new Set([...tools, ...d.tools])].map(tool => (
                            <div key={tool} className="flex items-center gap-1"><label key={tool} className="inline-flex items-center gap-2 text-sm">
                                <Toggle
                                    role="checkbox"
                                    checked={d.tools.includes(tool)}
                                    onChange={e =>
                                        update(
                                            'tools',
                                            e.target.checked
                                                ? [...d.tools, tool]
                                                : d.tools.filter(t => t !== tool)
                                        )
                                    }
                                />
                                {tool}
                            </label><HelpTooltip ariaLabel="Help for this setting" content="Allow this draft agent to use this tool. Global tool permissions still apply."/></div>
                        ))}
                    </div>
                </fieldset>
                {advanced.map(key => (
                    <Field
                        key={key}
                        label={key === 'role_label' ? 'Role label' : 'Audio profile'}
                        hint={reason(key)}
                     help={key === 'role_label' ? 'Short role description shown for this agent.' : 'Saved audio profile used for this agent’s calls.'}>
                        <TextInput
                            value={d.advanced[key]}
                            onChange={e => update('advanced', { ...d.advanced, [key]: e.target.value })}
                        />
                    </Field>
                ))}
            </fieldset>
            <div className="mt-4 flex flex-wrap gap-2">{children}</div>
        </Card>
    );
}
