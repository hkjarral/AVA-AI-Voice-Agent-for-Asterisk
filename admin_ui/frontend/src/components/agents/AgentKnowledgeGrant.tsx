import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import hostedGuide from '../../content/elevenlabs-knowledge.md?raw';
import axios from 'axios';
import { Button, Field, Select } from '../ui';
import type { AgentToolState } from './agentToolConfig';

export function AgentKnowledgeGrant({
    state,
    onChange,
    providerKind,
    hasLocalPrompt,
}: {
    providerKind?: string | null;
    hasLocalPrompt?: boolean;
    state: AgentToolState;
    onChange: (value: AgentToolState) => void;
}) {
    const [folders, setFolders] = useState<string[] | null>(null),
        [failed, setFailed] = useState(false);
    useEffect(() => {
        let mounted = true;
        axios
            .get('/api/knowledge/tree')
            .then(({ data }) => {
                if (mounted) setFolders(data.folders);
            })
            .catch(() => {
                if (mounted) setFailed(true);
            });
        return () => {
            mounted = false;
        };
    }, []);
    const selected = state.knowledgeFolders ?? [];
    const stored = state.uneditedToolConfigs?.search_knowledge;
    const object = stored && typeof stored === 'object' ? (stored as Record<string, unknown>) : null;
    const unsupported =
        !state.knowledgeEdited &&
        stored !== undefined &&
        (!object ||
            Object.keys(object).length !== 1 ||
            !Array.isArray(object.folders) ||
            !object.folders.every(f => typeof f === 'string'));
    const hosted = providerKind === 'elevenlabs_agent';
    const storedOnly = selected.filter(f => !folders?.includes(f));
    return (
        <section className="space-y-2 rounded-lg border border-border p-3">
            <h3 className="font-semibold">Knowledge</h3>
            {hosted && (
                <div className="space-y-1 text-sm">
                    <p>
                        Hosted ElevenLabs requires an explicit local prompt on this AVA Agent and a client
                        tool in the ElevenLabs dashboard with signature{' '}
                        <code>search_knowledge(query: string)</code>.
                    </p>
                    <details>
                        <summary className="cursor-pointer font-medium">Set up ElevenLabs Knowledge search</summary>
                        <div className="mt-2 space-y-3 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6">
                            <ReactMarkdown>{hostedGuide}</ReactMarkdown>
                        </div>
                    </details>
                    {!hasLocalPrompt && selected.length > 0 && (
                        <p role="status">
                            Knowledge is inactive until you save a local prompt on this Agent.
                        </p>
                    )}
                </div>
            )}
            {unsupported && (
                <div className="space-y-2 text-sm">
                    <p>
                        This stored knowledge grant has an unsupported format. Replacing it keeps the listed
                        folders and removes other knowledge settings.
                    </p>
                    <Button variant="secondary" onClick={() => onChange({ ...state, knowledgeEdited: true })}>
                        Replace unsupported knowledge settings
                    </Button>
                </div>
            )}
            <Field
                help="Select existing folders this Agent may search. The selected grant applies to new calls."
                label="Knowledge folders"
                hint={
                    selected.length
                        ? 'These folders are assigned to this agent.'
                        : 'With no folders selected, this agent has no knowledge tool.'
                }
            >
                <Select
                    multiple
                    value={selected}
                    disabled={!folders || !!state.storedJson?.tool_configs_json || unsupported}
                    onChange={e =>
                        onChange({
                            ...state,
                            knowledgeFolders: Array.from(e.target.selectedOptions, o => o.value),
                            knowledgeEdited: true,
                        })
                    }
                >
                    {folders?.map(f => (
                        <option key={f} value={f}>
                            {f}
                        </option>
                    ))}
                    {storedOnly.map(f => (
                        <option key={f} value={f}>
                            {f}
                            {folders ? ' (unavailable)' : ''}
                        </option>
                    ))}
                </Select>
            </Field>
            {failed && <p role="status">Folder list unavailable. Existing grants are preserved.</p>}
        </section>
    );
}
