import { useEffect, useState } from 'react';
import axios from 'axios';
import { Field, Select } from '../ui';
import type { AgentToolState } from './agentToolConfig';

export function AgentKnowledgeGrant({
    state,
    onChange,
}: {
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
    const storedOnly = selected.filter(f => !folders?.includes(f));
    return (
        <section className="space-y-2 rounded-lg border border-border p-3">
            <h3 className="font-semibold">Knowledge</h3>
            <Field
                label="Knowledge folders"
                hint={
                    selected.length
                        ? 'The agent can search these folders during a call.'
                        : 'With no folders selected, this agent has no knowledge tool.'
                }
            >
                <Select
                    multiple
                    value={selected}
                    disabled={!folders || !!state.storedJson?.tool_configs_json}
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
