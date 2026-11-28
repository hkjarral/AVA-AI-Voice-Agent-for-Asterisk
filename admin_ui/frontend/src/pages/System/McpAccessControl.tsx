import ReactMarkdown from 'react-markdown';
import clientGuide from '../../content/mcp-client.md?raw';
import axios from 'axios';
import {useEffect, useState} from 'react';
import {Button, TextInput, Toggle} from '../../components/ui';
import HelpTooltip from '../../components/ui/HelpTooltip';

const path = '/api/users/mcp-server';

export default function McpAccessControl() {
    const url = new URL('/api/v1/mcp', window.location.origin).href;
    const [copyMessage, setCopyMessage] = useState('');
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
            <HelpTooltip content="External MCP clients can use this URL with a token that has the MCP scope and the read permissions they need."/>
        </div>
        <div className="mt-3 flex flex-wrap items-end gap-2">
            <div  className="flex items-center gap-1"><label className="min-w-0 flex-1 text-sm">MCP client URL
                <TextInput type="url" readOnly value={url} className="mt-1"
                    onFocus={event => event.currentTarget.select()} />
            </label><HelpTooltip ariaLabel="Help for this setting" content="Address to copy into your MCP client. Keep access credentials private."/></div>
            <Button variant="secondary" onClick={async () => {
                try {
                    await navigator.clipboard.writeText(url);
                    setCopyMessage('MCP URL copied.');
                } catch {
                    setCopyMessage('Select the URL and copy it manually.');
                }
            }}>Copy MCP URL</Button>
        </div>
        <details className="mt-3 text-sm">
            <summary className="cursor-pointer font-medium">Connect a read-only MCP client</summary>
            <div className="mt-3 space-y-3 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6">
                <ReactMarkdown>{clientGuide}</ReactMarkdown>
            </div>
        </details>
        {copyMessage && <p role="status" className="mt-1 text-sm">{copyMessage}</p>}
        {message && <p role="status" className="mt-1 text-sm">{message} {enabled === null &&
            <Button variant="secondary" onClick={() => setAttempt(value => value+1)}>Reload</Button>}</p>}
    </div>;
}
