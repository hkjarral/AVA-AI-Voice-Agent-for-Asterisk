import {Link} from 'react-router-dom';
import {ToolDirectoryCounts,ToolDirectoryTabs} from '../components/config/ToolDirectoryNavigation';
import {agentsUsingServer,type ToolAgent} from '../components/config/mcpAgentUsage';
import {displayToolURL} from '../components/config/ToolURLInput';
import {formatAgo} from '../utils/formatDate';
import HelpTooltip from '../components/ui/HelpTooltip';
import { ExternalToolSetupGuide } from '../components/config/ExternalToolSetupGuide';
import { Button, StatusBadge, TextInput, Toggle } from '@/components/ui';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import axios from 'axios';
import { toast } from 'sonner';
import {PageHeader} from '../components/ui/PageHeader';
import {SaveBar} from '../components/ui/SaveBar';
import {useYamlSettings} from '../hooks/useYamlSettings';
import { Plus, RefreshCw, AlertCircle, Trash2 } from 'lucide-react';
import { YamlErrorBanner } from '../components/ui/YamlErrorBanner';
import { ConfigCard } from '../components/ui/ConfigCard';
import { Modal } from '../components/ui/Modal';
import { FormInput, FormLabel } from '../components/ui/FormComponents';

type MCPStatus = {
    enabled: boolean;
    servers: Record<string, any>;
    tool_routes?: Record<string, any>;
};

type ServerForm = {
    id: string;
    // ID of the server being edited; unset for a new entry.
    originalId?: string;
    // Unset until the switch is used: the saved value, which may be text such as ${VAR}, is then kept.
    enabled?: boolean;
    transport: string;
    commandExec: string;
    commandArgs: string;
    cwd?: string;
    defaults: {
        timeout_ms: number;
        slow_response_threshold_ms: number;
        slow_response_message: string;
    };
    restart: {
        enabled: boolean;
        max_restarts: number;
        backoff_ms: number;
    };
    env: Array<{ key: string; value: string; redacted?: boolean }>;
    tools: Array<{
        name: string;
        expose_as?: string;
        description?: string;
        speech_field?: string;
        speech_template?: string;
        timeout_ms?: number;
        slow_response_threshold_ms?: number;
        slow_response_message?: string;
    }>;
};

const readOnlyServerURL=(value:any):string=>{
    if(typeof value!=='string')return displayToolURL(value);
    try{const url=new URL(value);return `${url.origin}${url.pathname}`;}catch{return 'Configured URL';}
};
const _parseArgLine = (raw: string): string[] => {
    const s = (raw || '').trim();
    if (!s) return [];
    return s.split(/\s+/g).filter(Boolean);
};

const MCPPage = ({embedded=false}:{embedded?:boolean}) => {
    const { confirm } = useConfirmDialog();
    const [status, setStatus] = useState<MCPStatus | null>(null);
    const [lastChecked,setLastChecked]=useState<number|null>(null);
    const [clock,setClock]=useState(()=>Date.now());
    useEffect(()=>{const tick=setInterval(()=>setClock(Date.now()),15000);return ()=>clearInterval(tick);},[]);
    const [attempts,setAttempts]=useState<Record<string,{at:string;error?:string}>>({});
    const [agents,setAgents]=useState<ToolAgent[]|null>(null);
    const [statusLoading, setStatusLoading] = useState(false);
    const [editing, setEditing] = useState(false);
    const [serverForm, setServerForm] = useState<ServerForm | null>(null);
    const [testRunning, setTestRunning] = useState<Record<string, boolean>>({});

    useEffect(() => {
        void fetchStatus();
        let current=true;
        axios.get('/api/agents').then(({data})=>{if(current)setAgents(Array.isArray(data)?data:null);}).catch(()=>{if(current)setAgents(null);});
        return ()=>{current=false;};
    }, []);

    const fetchStatus = async () => {
        setStatusLoading(true);
        try {
            const res = await axios.get('/api/mcp/status');
            setStatus(res.data);
            setLastChecked(Date.now());setClock(Date.now());
        } catch (err) {
            console.warn('Failed to load MCP status (ai-engine may be down)', err);
            setStatus(null);
        } finally {
            setStatusLoading(false);
        }
    };

    const {form, config, yamlError, setConfig} = useYamlSettings(async () => {
        try {
            const response = await axios.post('/api/system/containers/ai_engine/reload');
            if (response.data?.restart_required) toast.warning('AI Engine needs a full restart for some MCP changes.');
        } catch {
            toast.warning('MCP settings were saved. AI Engine reload failed.');
        } finally {
            await fetchStatus();
        }
    });
    const mcpConfig = config.mcp || {};
    const servers: Record<string, any> = mcpConfig.servers || {};
    // A save can finish while a question is open: what follows the answer builds on the settings as they are then.
    const latest = useRef(config);
    latest.current = config;

    // A server deleted while its form was open counts as off.
    const savedEnabled = (id = '', from = servers) => Object.prototype.hasOwnProperty.call(from, id) ? from[id]?.enabled ?? true : false;

    const updateMcp = (patch: any) => {
        setConfig({ ...latest.current, mcp: { ...(latest.current.mcp || {}), ...patch } });
    };

    const openAddServer = () => {
        setServerForm({
            id: '',
            enabled: true,
            transport: 'stdio',
            commandExec: '',
            commandArgs: '',
            cwd: '',
            defaults: {
                timeout_ms: 10000,
                slow_response_threshold_ms: 0,
                slow_response_message: 'Let me look that up for you, one moment...',
            },
            restart: { enabled: true, max_restarts: 5, backoff_ms: 1000 },
            env: [],
            tools: [],
        });
        setEditing(true);
    };

    const openEditServer = (id: string) => {
        const s = servers[id] || {};
        const cmd = Array.isArray(s.command) ? s.command : [];
        setServerForm({
            id,
            originalId: id,
            transport: s.transport || 'stdio',
            commandExec: cmd[0] || '',
            commandArgs: (cmd.slice(1) || []).join(' '),
            cwd: s.cwd || '',
            defaults: {
                timeout_ms: s.defaults?.timeout_ms ?? 10000,
                slow_response_threshold_ms: s.defaults?.slow_response_threshold_ms ?? 0,
                slow_response_message: s.defaults?.slow_response_message ?? 'Let me look that up for you, one moment...',
            },
            restart: {
                enabled: s.restart?.enabled ?? true,
                max_restarts: s.restart?.max_restarts ?? 5,
                backoff_ms: s.restart?.backoff_ms ?? 1000,
            },
            env: Object.entries(s.env || {}).map(([k, v]: any) => {
                const value = String(v);
                const isRef = /^\$\{[A-Za-z0-9_]+\}$/.test(value);
                return isRef ? { key: String(k), value } : { key: String(k), value: '', redacted: true };
            }),
            tools: Array.isArray(s.tools) ? s.tools : [],
        });
        setEditing(true);
    };

    const saveServerForm = async () => {
        if (!serverForm) return;
        const id = (serverForm.id || '').trim();
        if (!id) {
            toast.error('Server ID is required');
            return;
        }
        if (!/^[a-zA-Z0-9_]+$/.test(id)) {
            toast.error('Server ID must be provider-safe (letters, numbers, underscores)');
            return;
        }
        const cmd = [serverForm.commandExec.trim(), ..._parseArgLine(serverForm.commandArgs)].filter(Boolean);
        if (cmd.length === 0) {
            toast.error('Command is required');
            return;
        }

        const envObj: Record<string, string> = {};
        for (const row of serverForm.env) {
            const k = (row.key || '').trim();
            if (!k) continue;
            const v = String(row.value || '').trim();
            if (row.redacted && !v) {
                const existing = servers[id]?.env?.[k];
                if (typeof existing === 'string') envObj[k] = existing;
                continue;
            }
            envObj[k] = v;
        }
        const unsafeEnv = Object.entries(envObj).filter(([_k, v]) => v && !/^\$\{[A-Za-z0-9_]+\}$/.test(v));
        if (unsafeEnv.length > 0) {
            const names = unsafeEnv.map(([k]) => k).join(', ');
            const confirmed = await confirm({
                title: 'Potential Security Risk',
                description: `Some env values are not placeholders like \${VAR} (keys: ${names}). This may expose secrets in YAML/UI. Continue?`,
                confirmText: 'Continue Anyway',
                variant: 'destructive'
            });
            if (!confirmed) return;
        }

        const toolList = (serverForm.tools || [])
            .map((t) => ({ ...t, name: String(t.name || '').trim(), expose_as: t.expose_as ? String(t.expose_as).trim() : undefined }))
            .filter((t) => !!t.name);
        const seenToolNames = new Set<string>();
        for (const t of toolList) {
            if (seenToolNames.has(t.name)) {
                toast.error(`Duplicate tool override name: ${t.name}`);
                return;
            }
            seenToolNames.add(t.name);
            if (t.expose_as && !/^[a-zA-Z0-9_]+$/.test(t.expose_as)) {
                toast.error(`Invalid expose_as '${t.expose_as}' (letters, numbers, underscores)`);
                return;
            }
        }

        // Keep fields this form doesn't edit (such as speak_field, share_error_text, send_call_context),
        // but only for the server being edited: a new entry that reuses an ID starts clean.
        const current: Record<string, any> = latest.current.mcp?.servers || {};
        const kept = serverForm.originalId === id ? { ...(current[id] || {}) } : {};
        const cwd = (serverForm.cwd || '').trim() || undefined;
        // A new command, working directory or environment (e.g. PATH) can run a different program: it must be trusted
        // again with call data, speaking to callers word for word and sharing its error text. Compare the stored values exactly as the
        // runtime launches them, untrimmed.
        const keptEnv: Record<string, unknown> = kept.env || {};
        const sameEnv = Object.keys(keptEnv).length === Object.keys(envObj).length
            && Object.entries(envObj).every(([k, v]) => keptEnv[k] === v);
        if (JSON.stringify(kept.command) !== JSON.stringify(cmd) || (kept.cwd ?? undefined) !== cwd || !sameEnv) {
            delete kept.send_call_context;
            delete kept.speak_field;
            delete kept.share_error_text;
        }
        const nextServers = { ...current };
        nextServers[id] = {
            ...kept,
            enabled: serverForm.enabled ?? savedEnabled(serverForm.originalId, current),
            transport: serverForm.transport || 'stdio',
            command: cmd,
            cwd,
            env: envObj,
            defaults: serverForm.defaults,
            restart: serverForm.restart,
            tools: toolList,
        };

        updateMcp({ enabled: latest.current.mcp?.enabled ?? false, servers: nextServers });
        setEditing(false);
        setServerForm(null);
    };

    const deleteServer = async (id: string) => {
        const confirmed = await confirm({
            title: 'Delete this MCP server?',
            description: 'Its tools are removed from every agent. Saving reloads the AI Engine.',
            confirmText: 'Delete',
            variant: 'destructive'
        });
        if (!confirmed) return;
        const nextServers = { ...latest.current.mcp?.servers };
        delete nextServers[id];
        updateMcp({ enabled: latest.current.mcp?.enabled ?? false, servers: nextServers });
    };

    const testServer = async (id: string) => {
        setTestRunning(prev => ({ ...prev, [id]: true }));
        const at=new Date().toLocaleTimeString();
        setAttempts(previous=>({...previous,[id]:{at}}));
        try {
            const res = await axios.post(`/api/mcp/servers/${id}/test`);
            if (res.data.ok) {
                toast.success(`MCP server '${id}' OK`, { description: `Tools: ${(res.data.tools || []).join(', ')}` });
            } else {
                setAttempts(previous=>({...previous,[id]:{at,error:String(res.data.error||'Unknown error')}}));
                toast.error(`MCP server '${id}' failed`, { description: res.data.error || 'unknown error' });
            }
        } catch (err: any) {
            setAttempts(previous=>({...previous,[id]:{at,error:'Test request failed. Refresh status for the latest server error.'}}));
            toast.error('MCP test failed', { description: err.response?.data?.detail || err.message });
        } finally {
            setTestRunning(prev => ({ ...prev, [id]: false }));
            await fetchStatus();
        }
    };

    const serverEntries = useMemo(() => Object.entries(servers || {}), [servers]);

    if (form.loading) return <div className="p-8 text-center text-muted-foreground">Loading configuration...</div>;
    if (!form.value && form.error != null) return <div role="alert">Could not load configuration. <button onClick={form.reload}>Retry</button></div>;
    if (yamlError) {
        return (
            <div className="space-y-4 p-6">
                <YamlErrorBanner error={yamlError} />
                <div className="flex items-center justify-between rounded-md border border-red-500/30 bg-red-500/10 p-4 text-red-700 dark:text-red-400">
                    <div className="flex items-center">
                        <AlertCircle className="mr-2 h-5 w-5" />
                        MCP editing is disabled while `config/ai-agent.yaml` has YAML errors. Fix the YAML and reload.
                    </div>
                    <button
                        onClick={() => window.location.reload()}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-red-500 text-white hover:bg-red-600 font-medium"
                    >
                        Reload
                    </button>
                </div>
            </div>
        );
    }

    const connectedCount = serverEntries.filter(([id]) => status?.servers?.[id]?.up === true).length;
    const notRespondingCount = serverEntries.filter(([id, s]) => s.enabled !== false && status?.servers?.[id]?.up === false).length;
    return (
        <div className="space-y-6">
            <div><PageHeader title={embedded?'Tools':'MCP Servers'} description={embedded?undefined:"Configure tools that connect through Model Context Protocol. Saving reloads AI Engine."} actions={
                <div className="flex flex-wrap gap-2">

                    <SaveBar dirty={form.dirty} saving={form.saving} error={form.error} lastResult={form.lastResult}
                        onSave={form.save} onReset={form.reset}/>
                </div>
            }/>{embedded&&<div className="mt-2 flex items-center gap-2 text-xs text-muted-foreground tabular-nums"><span aria-hidden="true" className="h-2 w-2 rounded-full bg-muted-foreground"/><ToolDirectoryCounts config={config} status={status}/></div>}</div>

            {embedded&&<ToolDirectoryTabs/>}
            <p className="rounded-md border border-dashed px-3 py-2 text-xs text-muted-foreground">Saving reloads the AI Engine.</p>
            <ConfigCard className="p-0">
                <div className="flex items-center justify-between gap-4 px-4 py-3">
                    <div>
                        <div className="text-sm font-medium">MCP enabled</div>
                        <p className="text-xs text-muted-foreground">When on, MCP servers can register tools into the agent tool registry. Agents still choose which MCP tools they may use (Agents → Tools).</p>
                    </div>
                    <Toggle aria-label="Enable MCP"
                        checked={!!mcpConfig.enabled}
                        onChange={(e) => updateMcp({ enabled: e.target.checked })}
                    />
                </div>
                <div className="border-t px-4 py-1"><ExternalToolSetupGuide title="Connect an MCP tool server" summary="How to connect an MCP tool server"/></div>
            </ConfigCard>
            <section aria-labelledby="mcp-servers-title" className="space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex flex-wrap items-baseline gap-3"><h2 id="mcp-servers-title" className="text-base font-medium">Configured servers</h2>
                    <span className="text-xs text-muted-foreground tabular-nums">Defined in YAML · {serverEntries.length} · {connectedCount} connected · {notRespondingCount} not responding · {lastChecked ? `status checked ${formatAgo(lastChecked, clock)}` : 'status not checked'}</span></div>
                    <div className="flex flex-wrap gap-2">
                    <Button variant="secondary" onClick={fetchStatus} disabled={statusLoading}>
                        <RefreshCw aria-hidden="true" className={`w-4 h-4 mr-2 ${statusLoading ? 'animate-spin' : ''}`} />
                        Refresh status
                    </Button>
                    <Button onClick={openAddServer}>+ Add server</Button>
                    </div>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 mt-4">
                    {serverEntries.map(([id, s]) => {
                        const st = status?.servers?.[id];
                        const up = st?.up;
                        const discoveredCount = (st?.discovered_tools || []).length;
                        const registeredCount = (st?.registered_tools || []).length;
                        const usedBy=agents?agentsUsingServer(id,status,agents):null;
                        const cmd = Array.isArray(s.command) ? s.command.join(' ') : '';
                        return (
                            <ConfigCard key={id} className="group flex flex-col p-4">
                                <div className="flex flex-1 flex-col gap-3">
                                    <div className="min-w-0">
                                        <div className="flex flex-wrap items-center gap-2">
                                            <h3 className="text-sm font-semibold">{id}</h3>
                                            {(s.enabled !== false || up) && <StatusBadge tone={typeof up!=='boolean'?'neutral':up?'completed':'failed'}>{typeof up!=='boolean'?'Status unavailable':up?'Connected':'Not responding'}</StatusBadge>}
                                            {s.enabled === false && <StatusBadge>Disabled</StatusBadge>}
                                        </div>
                                        <div className="mt-1 text-xs text-muted-foreground">{s.transport==='streamable_http'?'Streamable HTTP':'stdio'}</div>
                                        <p className="mt-1 break-all font-mono text-xs">{s.transport==='streamable_http'?readOnlyServerURL(s.url):cmd || '(not set)'}</p>
                                        <div className="mt-2 text-xs text-muted-foreground tabular-nums">
                                            Tools · discovered <b className="font-medium text-foreground">{st?discoveredCount:'—'}</b> · registered <b className="font-medium text-foreground">{st?registeredCount:'—'}</b>
                                        </div>
                                        <div className="mt-2 flex flex-wrap gap-1">{(st?.registered_tools||[]).map((name:string)=><span key={name} className="rounded border px-2 py-0.5 text-xs">{name}</span>)}</div>
                                        <div className="mt-2 flex flex-wrap items-center gap-1 text-xs"><span className="text-muted-foreground">Used by</span>{!agents||!st?<span>Usage unavailable</span>:usedBy?.length?usedBy.map(agent=><Link key={agent.slug} to={`/agents/${encodeURIComponent(agent.slug)}/edit?section=tools`} className="rounded-full border px-2 py-0.5 text-brand-text">{agent.display_name||agent.slug}</Link>):<span>No agents</span>}</div>
                                        {st?.last_error && <div className="mt-2 text-xs text-danger">Last engine attempt: unavailable · Error: {String(st.last_error)}. Tools stay unregistered until Test succeeds.</div>}
                                        {attempts[id]&&<div className="mt-1 text-xs">Last engine attempt: unavailable{attempts[id].error&&<span className="text-destructive"> · {attempts[id].error}</span>}</div>}
                                    </div>
                                    <div className="mt-auto flex flex-wrap items-center gap-2">
                                        <span className="mr-auto text-xs text-muted-foreground tabular-nums">{lastChecked ? `Checked ${formatAgo(lastChecked, clock)}` : 'Not checked'}</span>
                                        <button
                                            onClick={() => testServer(id)}
                                            disabled={!!testRunning[id]}
                                            className="inline-flex items-center rounded-md border px-2 py-1 text-xs hover:bg-accent disabled:opacity-50"
                                            title="Test (runs in AI Engine container)"
                                        >
                                            {testRunning[id] ? 'Testing...' : 'Test'}
                                        </button>
                                        <button
                                            onClick={() => openEditServer(id)}
                                            className="inline-flex items-center rounded-md border px-2 py-1 text-xs hover:bg-accent"
                                        >
                                            Edit
                                        </button>
<details className="relative"><summary aria-label={`More actions for ${id}`} className="cursor-pointer list-none rounded-md border px-2 py-1 text-xs hover:bg-accent">⋯</summary><div className="absolute right-0 z-10 rounded-md border bg-card p-1 text-sm shadow">                                        <button
                                            onClick={() => deleteServer(id)}
                                            className="rounded px-2 py-1.5 text-left text-destructive hover:bg-destructive/10"
                                            aria-label={`Delete server ${id} from config`}
                                            title={`Delete server ${id} from config`}
                                        >
                                            Delete
                                        </button></div></details>
                                    </div>
                                </div>
                            </ConfigCard>
                        );
                    })}
                    {serverEntries.length === 0 && (
                        <div className="p-8 border border-dashed rounded-lg text-center text-muted-foreground">
                            No MCP servers configured. Click “Add server” to create one.
                        </div>
                    )}
                </div>
            </section>
            <div className="flex flex-wrap justify-between gap-2 rounded-xl border bg-card px-4 py-3 text-xs text-muted-foreground"><span>Edit keeps the full form (command, arguments, working directory, timeouts, restarts, environment, tool overrides). ⋯ holds Delete.</span></div>

            <Modal
                isOpen={editing}
                onClose={() => { setEditing(false); setServerForm(null); }}
                title={serverForm?.id ? `Edit MCP Server: ${serverForm.id}` : 'Add MCP Server'}
                size="lg"
                footer={
                    <>
                        <button
                            onClick={() => { setEditing(false); setServerForm(null); }}
                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground h-9 px-4 py-2"
                        >
                            Cancel
                        </button>
                        <button
                            onClick={saveServerForm}
                            className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring bg-primary text-primary-foreground shadow hover:bg-primary/90 h-9 px-4 py-2"
                        >
                            Save Server
                        </button>
                    </>
                }
            >
                {serverForm && (
                    <div className="space-y-6">
                        <div className="flex items-center justify-between">
                            <div>
                                <div className="flex items-center gap-1 font-medium">Enabled<HelpTooltip content="Disabled servers are ignored by the AI Engine after saving."/></div>
                                <p className="text-sm text-muted-foreground">Disabled servers are ignored by the AI Engine.</p>
                            </div>
                            <Toggle role="checkbox" aria-label="Enable server"
                                checked={serverForm.enabled ?? savedEnabled(serverForm.originalId) !== false}
                                onChange={(e) => setServerForm({ ...serverForm, enabled: e.target.checked })}
                            />
                        </div>

                        <FormInput
                            label="Server ID"
                            value={serverForm.id}
                            onChange={(e) => setServerForm({ ...serverForm, id: e.target.value })}
                            placeholder="e.g., weather"
                            tooltip="Provider-safe identifier (letters, numbers, underscores)."
                        />

                        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                            <FormInput
                                label="Command Executable"
                                value={serverForm.commandExec}
                                onChange={(e) => setServerForm({ ...serverForm, commandExec: e.target.value })}
                                placeholder="python3"
                                tooltip="First argv element (executable)."
                            />
                            <FormInput
                                label="Command Arguments"
                                value={serverForm.commandArgs}
                                onChange={(e) => setServerForm({ ...serverForm, commandArgs: e.target.value })}
                                placeholder="-m my_mcp_server"
                                tooltip="Space-separated argv (basic split). Prefer simple args; complex quoting should be avoided."
                            />
                        </div>

                        <FormInput
                            label="Working Directory (optional)"
                            value={serverForm.cwd || ''}
                            onChange={(e) => setServerForm({ ...serverForm, cwd: e.target.value })}
                            placeholder="/app/mcp_servers/weather"
                            tooltip="Working directory for the spawned MCP process. Leave blank to inherit the AI Engine's CWD."
                        />

                        <div className="space-y-3">
                            <FormLabel tooltip="Default execution behavior for tools on this server.">
                                Defaults
                            </FormLabel>
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                                <FormInput
                                    label="Timeout (ms)"
                                    value={String(serverForm.defaults.timeout_ms)}
                                    onChange={(e) => setServerForm({ ...serverForm, defaults: { ...serverForm.defaults, timeout_ms: Number(e.target.value || 0) } })}
                                    placeholder="10000"
                                    tooltip="Hard upper bound for a single tool call before it's cancelled and an error is returned to the LLM."
                                />
                                <FormInput
                                    label="Slow Threshold (ms)"
                                    value={String(serverForm.defaults.slow_response_threshold_ms)}
                                    onChange={(e) => setServerForm({ ...serverForm, defaults: { ...serverForm.defaults, slow_response_threshold_ms: Number(e.target.value || 0) } })}
                                    placeholder="0"
                                    tooltip="If a tool call takes longer than this, the agent speaks the 'slow message' to keep the caller engaged. 0 disables."
                                />
                                <FormInput
                                    label="Slow Message"
                                    value={serverForm.defaults.slow_response_message}
                                    onChange={(e) => setServerForm({ ...serverForm, defaults: { ...serverForm.defaults, slow_response_message: e.target.value } })}
                                    placeholder="Let me look that up for you, one moment..."
                                    tooltip="Filler spoken to the caller when a tool call exceeds the slow threshold. Keep it short and natural."
                                />
                            </div>
                        </div>

                        <div className="space-y-3">
                            <FormLabel tooltip="Auto-restart behavior if the MCP server process exits.">
                                Restart Policy
                            </FormLabel>
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                                <div className="flex items-center justify-between p-3 rounded-md border border-border bg-card/50">
                                    <div>
                                        <p className="text-sm font-medium">Enabled</p>
                                        <p className="text-xs text-muted-foreground">Auto-restart on crash</p>
                                    </div>
                                    <Toggle
                                        role="checkbox"
                                        className="h-4 w-4"
                                        aria-label="Restart server on crash"
                                        checked={!!serverForm.restart.enabled}
                                        onChange={(e) => setServerForm({ ...serverForm, restart: { ...serverForm.restart, enabled: e.target.checked } })}
                                    />
                                </div>
                                <FormInput
                                    label="Max Restarts"
                                    value={String(serverForm.restart.max_restarts)}
                                    onChange={(e) => setServerForm({ ...serverForm, restart: { ...serverForm.restart, max_restarts: Number(e.target.value || 0) } })}
                                    placeholder="5"
                                    tooltip="Total restart attempts before the supervisor gives up and marks the server unavailable."
                                />
                                <FormInput
                                    label="Backoff (ms)"
                                    value={String(serverForm.restart.backoff_ms)}
                                    onChange={(e) => setServerForm({ ...serverForm, restart: { ...serverForm.restart, backoff_ms: Number(e.target.value || 0) } })}
                                    placeholder="1000"
                                    tooltip="Delay between restart attempts. Doubles on consecutive failures (exponential backoff)."
                                />
                            </div>
                        </div>

                        <div className="space-y-3">
                            <FormLabel tooltip="Environment variables passed to the MCP server process. Prefer placeholders like ${VAR}. Non-placeholder values are redacted when editing.">
                                Environment (optional)
                            </FormLabel>
                            <div className="space-y-2">
                                {serverForm.env.map((row, idx) => (
                                    <div key={idx} className="grid grid-cols-5 gap-2 items-center">
                                        <TextInput
                                            className="col-span-2 bg-transparent"
                                            aria-label={`Environment variable name ${idx + 1}`}
                                            placeholder="KEY"
                                            value={row.key}
                                            onChange={(e) => {
                                                const next = [...serverForm.env];
                                                next[idx] = { ...row, key: e.target.value };
                                                setServerForm({ ...serverForm, env: next });
                                            }}
                                        />
                                        <TextInput
                                            className="col-span-2 bg-transparent"
                                            aria-label={`Environment variable value ${idx + 1}`}
                                            placeholder={row.redacted ? "<redacted>" : "${ENV_VAR}"}
                                            value={row.value}
                                            onChange={(e) => {
                                                const next = [...serverForm.env];
                                                next[idx] = { ...row, value: e.target.value, redacted: false };
                                                setServerForm({ ...serverForm, env: next });
                                            }}
                                        />
                                        <button
                                            className="p-2 rounded-md border border-input hover:bg-destructive/10 hover:text-destructive"
                                            onClick={() => {
                                                const next = serverForm.env.filter((_, i) => i !== idx);
                                                setServerForm({ ...serverForm, env: next });
                                            }}
                                            aria-label={`Remove ${row.key || `environment variable ${idx + 1}`}`}
                                            title={`Remove ${row.key || `environment variable ${idx + 1}`}`}
                                        >
                                            <Trash2 className="w-4 h-4" />
                                        </button>
                                    </div>
                                ))}
                                <button
                                    className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring border border-input bg-background shadow-sm hover:bg-accent hover:text-foreground h-9 px-4 py-2"
                                    onClick={() => setServerForm({ ...serverForm, env: [...serverForm.env, { key: '', value: '' }] })}
                                >
                                    <Plus className="w-4 h-4 mr-2" />
                                    Add Env Var
                                </button>
                            </div>
                        </div>

                        <div className="space-y-3">
                            <FormLabel tooltip="Optional allowlist and overrides. If empty, all discovered tools are registered automatically.">
                                Tool Overrides (optional)
                            </FormLabel>
                            <div className="space-y-2">
                                {serverForm.tools.map((t, idx) => (
                                    <div key={idx} className="p-3 rounded-md border border-border bg-card/50 space-y-3">
                                        <div className="flex items-center justify-between">
                                            <p className="text-sm font-medium">Tool #{idx + 1}</p>
                                            <button
                                                className="p-2 rounded-md border border-input hover:bg-destructive/10 hover:text-destructive"
                                                onClick={() => {
                                                    const next = serverForm.tools.filter((_, i) => i !== idx);
                                                    setServerForm({ ...serverForm, tools: next });
                                                }}
                                                aria-label={`Remove tool override ${t.name || idx + 1}`}
                                                title={`Remove tool override ${t.name || idx + 1}`}
                                            >
                                                <Trash2 className="w-4 h-4" />
                                            </button>
                                        </div>
                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                            <FormInput
                                                label="Tool Name"
                                                value={t.name || ''}
                                                onChange={(e) => {
                                                    const next = [...serverForm.tools];
                                                    next[idx] = { ...t, name: e.target.value };
                                                    setServerForm({ ...serverForm, tools: next });
                                                }}
                                                placeholder="get_weather_by_city"
                                                tooltip="The MCP tool name as discovered from the server (matches the server's tools/list output exactly)."
                                            />
                                            <FormInput
                                                label="Expose As (optional)"
                                                value={t.expose_as || ''}
                                                onChange={(e) => {
                                                    const next = [...serverForm.tools];
                                                    next[idx] = { ...t, expose_as: e.target.value };
                                                    setServerForm({ ...serverForm, tools: next });
                                                }}
                                                placeholder="mcp_weather_get_city"
                                                tooltip="Provider-safe name; if omitted, AI Engine auto-generates one."
                                            />
                                        </div>
                                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                            <FormInput
                                                label="Speech Field (optional)"
                                                value={t.speech_field || ''}
                                                onChange={(e) => {
                                                    const next = [...serverForm.tools];
                                                    next[idx] = { ...t, speech_field: e.target.value };
                                                    setServerForm({ ...serverForm, tools: next });
                                                }}
                                                placeholder="atis_text"
                                                tooltip="Field from the tool's JSON response that the agent should speak verbatim. Skips LLM summarization of that field."
                                            />
                                            <FormInput
                                                label="Speech Template (optional)"
                                                value={t.speech_template || ''}
                                                onChange={(e) => {
                                                    const next = [...serverForm.tools];
                                                    next[idx] = { ...t, speech_template: e.target.value };
                                                    setServerForm({ ...serverForm, tools: next });
                                                }}
                                                placeholder="The ATIS for {icao} is {atis_text}"
                                                tooltip="Template for the spoken reply. {field} placeholders are filled from the tool's response JSON."
                                            />
                                        </div>
                                    </div>
                                ))}
                                <button
                                    className="inline-flex items-center justify-center whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring border border-input bg-background shadow-sm hover:bg-accent hover:text-foreground h-9 px-4 py-2"
                                    onClick={() => setServerForm({ ...serverForm, tools: [...serverForm.tools, { name: '' }] })}
                                >
                                    <Plus className="w-4 h-4 mr-2" />
                                    Add Tool Override
                                </button>
                            </div>
                        </div>
                    </div>
                )}
            </Modal>
        </div>
    );
};

export default MCPPage;
