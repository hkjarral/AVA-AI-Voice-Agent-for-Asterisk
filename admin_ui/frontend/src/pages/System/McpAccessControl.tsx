import axios from 'axios';
import {useEffect, useState} from 'react';
import {Button, Toggle} from '../../components/ui';
import HelpTooltip from '../../components/ui/HelpTooltip';

const path = '/api/users/mcp-server';

export default function McpAccessControl() {
    const [enabled, setEnabled] = useState<boolean|null>(null);
    const [attempt, setAttempt] = useState(0);
    const [busy, setBusy] = useState(false);
    const [message, setMessage] = useState('');
    useEffect(() => {
        const controller = new AbortController();
        axios.get<{enabled:boolean}>(path, {signal:controller.signal}).then(({data}) => {
            if (typeof data.enabled !== 'boolean') throw new Error();
            if (!controller.signal.aborted) setEnabled(data.enabled);
        }).catch(() => {
            if (!controller.signal.aborted) setMessage('MCP access settings could not be loaded.');
        });
        return () => controller.abort();
    }, [attempt]);

    async function change() {
        if (enabled === null || busy) return;
        setBusy(true);
        setMessage('');
        try {
            const {data} = await axios.put<{enabled:boolean}>(path, {enabled:!enabled, expected:enabled});
            if (typeof data.enabled !== 'boolean') throw new Error();
            setEnabled(data.enabled);
        } catch (error) {
            setMessage(axios.isAxiosError?.(error) && error.response?.status === 409
                ? 'Another administrator changed MCP access. Review the current setting.'
                : 'The change could not be confirmed. Checking the current setting.');
            setEnabled(null);
            setAttempt(value => value+1);
        } finally {
            setBusy(false);
        }
    }
    return <div>
        <div className="flex items-center gap-2">
            <label className="flex items-center gap-2">
                <Toggle checked={enabled === true} disabled={enabled === null || busy} onChange={change}/>
                Enable MCP server
            </label>
            <HelpTooltip content="External MCP clients can use /mcp with a token that has the MCP scope and the read permissions they need."/>
        </div>
        {message && <p role="status" className="mt-1 text-sm">{message} {enabled === null &&
            <Button variant="secondary" onClick={() => setAttempt(value => value+1)}>Reload</Button>}</p>}
    </div>;
}
