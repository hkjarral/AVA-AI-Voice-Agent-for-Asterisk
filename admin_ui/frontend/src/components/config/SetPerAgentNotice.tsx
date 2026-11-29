import {createContext, useContext, type ReactNode} from 'react';
import axios from 'axios';
import {Link} from 'react-router-dom';
import {useQuery} from '../../lib/query';
import {Button} from '../ui';

type AgentLink = {slug: string; display_name: string};
type Route = {
    name: string;
    kind: string;
    value: string | null;
    source: string;
    key?: string | null;
    provider_disabled?: boolean;
    value_hidden?: boolean;
    environment_managed?: boolean;
};
type AgentField = 'greeting' | 'prompt';
type Ownership = {
    deprecations: string[];
    usage: Record<string, AgentLink[]>;
    agent_text: Record<string, Record<AgentField, {owned: boolean; routes: Route[]}>>;
    unmanaged_routes: boolean;
};

function object(value:unknown): value is Record<string,unknown> {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Unknown ownership leaves legacy edits available, including during an Admin API upgrade. */
export function useTextOwnership(enabled = true) {
    return useQuery<Ownership>('agents/text-ownership', async () => {
        const {data} = await axios.get('/api/config/state?section=deprecations');
        if (!object(data) || !Array.isArray(data.deprecations) ||
            !data.deprecations.every(key => typeof key === 'string') ||
            typeof data.unmanaged_routes !== 'boolean' || !object(data.agent_text) || !object(data.usage) ||
            !Object.values(data.usage).every(users => Array.isArray(users) && users.every(user =>
                object(user) && typeof user.slug === 'string' && typeof user.display_name === 'string'))) {
            throw new Error('Route usage unavailable');
        }
        return data as Ownership;
    }, {enabled, staleMs:15_000});
}

type Scope = {prefix: string; existing: boolean; report?: Ownership; providerDisabled?:boolean};
const TextScope = createContext<Scope | null>(null);

/** `intro={false}` drops the "set per agent" sentence where the page already is the agent fallback (Agents → Defaults). */
export function SetPerAgentNotice({prefix, existing, report, providerDisabled, intro = true, children}: Scope & {intro?: boolean; children?:ReactNode}) {
    const unused = existing && report && !report.unmanaged_routes
        ? report.deprecations.filter(key => key.startsWith(prefix + '.') && !key.slice(prefix.length+1).includes('.') && !report.usage[key]?.length)
        : [];
    return <TextScope.Provider value={{prefix, existing, report, providerDisabled}}>
        <div className="space-y-1 text-sm text-muted-foreground">
            {intro && <p>Greeting and prompt are set per agent. <Link className="text-brand-text underline" to="/agents">Manage agents</Link></p>}
            {unused.map(key => <p key={key}>A value for <code>{key}</code> is still in your configuration file and is no longer used.</p>)}
        </div>
        {children}
    </TextScope.Provider>;
}

export function InheritedField({name, children}: {name:string; children:ReactNode}) {
    const scope = useContext(TextScope);
    if (!scope) return <>{children}</>;
    if (!scope.existing) return null;
    const users = scope.report?.usage[scope.prefix + '.' + name] ?? [];
    if (scope.report && !scope.report.unmanaged_routes && !users.length) return null;
    const field = ['initial_greeting', 'greeting'].includes(name) ? 'greeting' : 'prompt';
    return <div className="space-y-1">{children}
        {scope.providerDisabled && <p className="text-xs text-muted-foreground">Provider is disabled. This fallback applies when it is enabled.</p>}
        {users.length ? <p className="text-xs text-muted-foreground">
            Used by {users.length} {users.length === 1 ? 'agent that has' : 'agents that have'} no {field} of their own.{' '}
            {users.map((user,index) => <span key={user.slug}>{index > 0 && ', '}
                <Link className="text-brand-text underline" to={'/agents/'+encodeURIComponent(user.slug)+'/edit?section=conversation'}>{user.display_name}</Link>
            </span>)}
        </p> : <p className="text-xs text-muted-foreground">
            {scope.report ? 'Available to call routes that use YAML defaults.' : 'Agent usage is unavailable. The existing fallback can still be edited.'}
        </p>}
    </div>;
}

export function AgentTextRoutes({slug, field, report, adopt}: {
    slug:string; field:AgentField; report?:Ownership; adopt:(value:string)=>void;
}) {
    const text = report?.agent_text[slug]?.[field];
    if (!text || text.owned || !Array.isArray(text.routes) || !text.routes.length) return null;
    return <section aria-label={'Inherited '+field+' by route'} className="rounded border p-3 text-sm">
        <p className="font-medium">Inherited {field} by route</p>
        <p>Calls to this agent currently use the text shown for each route. Choosing a value and selecting Save Changes uses it for every route.</p>
        <ul className="space-y-2">{text.routes.map(route => {
            if (!route || typeof route.name !== 'string' || typeof route.kind !== 'string') return null;
            const sourceKnown = route.source === 'builtin' || route.source === 'llm_defaults' || (typeof route.source === 'string' && route.source.startsWith('provider:'));
            const value = sourceKnown && !route.environment_managed && !route.value_hidden && typeof route.value === 'string' ? route.value : null;
            return <li key={route.kind+':'+route.name}>
                <strong>{route.name}</strong> · {route.kind}{route.provider_disabled && ' (provider is disabled)'} · {route.key || route.source}
                <p className="whitespace-pre-wrap break-words">{value ?? (route.environment_managed ? 'Managed by environment' : route.value_hidden ? 'Value hidden' : !sourceKnown ? 'Value unavailable' : 'No configured text')}</p>
                {value !== null && <Button variant="secondary" size="sm" onClick={()=>adopt(value)}>Make this the agent’s {field}</Button>}
            </li>;
        })}</ul>
    </section>;
}

/** Only structured editors omit a key. The API preserves that key from the current file. */
export function omitUnusedText(config: Record<string,any>, report?:Ownership) {
    if (!report || report.unmanaged_routes) return config;
    let next = config;
    function omit(original:Record<string,any>, path:string[]): Record<string,any> {
        const [key,...rest] = path;
        if (!object(original) || !Object.prototype.hasOwnProperty.call(original,key)) return original;
        if (!rest.length) {
            const copy = {...original};
            delete copy[key];
            return copy;
        }
        const parent = original[key];
        if (!object(parent)) return original;
        const child = omit(parent,rest);
        return original[key] === child ? original : {...original,[key]:child};
    }
    const {usage} = report;
    const unused = new Set(report.deprecations);
    function visit(parent:unknown, path:string[], names:string[]) {
        if (!object(parent)) return;
        for (const name of names) {
            if (!Object.prototype.hasOwnProperty.call(parent,name)) continue;
            const field = [...path,name];
            const key = field.join('.');
            if (!usage[key]?.length && (unused.has(key) || parent[name] === '' || parent[name] === null)) {
                next = omit(next,field);
            }
        }
    }
    visit(config.llm,['llm'],['initial_greeting','prompt']);
    for (const [name,provider] of Object.entries(config.providers ?? {})) {
        visit(provider,['providers',name],['greeting','instructions','prompt']);
    }
    for (const [name,pipeline] of Object.entries(config.pipelines ?? {})) {
        if (object(pipeline) && object(pipeline.options)) {
            visit(pipeline.options.llm,['pipelines',name,'options','llm'],['system_prompt']);
        }
    }
    return next;
}
