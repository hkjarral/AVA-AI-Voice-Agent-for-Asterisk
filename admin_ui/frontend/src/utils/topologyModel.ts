export type Route = {
    kind: 'provider' | 'pipeline' | 'unresolved';
    provider_instance: string | null; provider_kind: string | null;
    pipeline_name: string | null; components: Partial<Record<'stt' | 'llm' | 'tts', string>>;
    mode: 'full_agent' | 'pipeline' | 'hybrid' | 'fully_local' | 'unresolved';
    local_components?: ('stt' | 'llm' | 'tts')[];
};
export type RuntimeCall = {
    reference: string; agent_slug: string | null; agent_name?: string;
    route_roles?: Partial<Record<'stt' | 'llm' | 'tts', 'local' | 'cloud' | 'provider' | 'none'>>;
    last_activity?: {state: 'greeting' | 'listening' | 'processing' | 'speaking'; at: string};
    effective_route: Route; routing_method: string | null;
    started_at: string | null; observed_at: string; status: string; conversation_state: string;
};
export type AgentCount = {agent_slug: string | null; agent_name?: string; count: number};
export type CatalogAgent = {slug: string; name: string; enabled: boolean; route: Pick<Route, 'kind' | 'provider_instance' | 'pipeline_name' | 'mode'>};
export type TopologyCatalog = {
    state: 'ready' | 'unavailable'; observed_at: string;
    providers: {name: string; kind: string | null; enabled: boolean; full_agent: boolean}[];
    pipelines: {name: string; components: Partial<Record<'stt' | 'llm' | 'tts', string | null>>; mode: Route['mode'];enabled?:boolean;local_components?:('stt'|'llm'|'tts')[];component_kinds?:Partial<Record<'stt'|'llm'|'tts',string|null>>}[];
    agents: CatalogAgent[];
};
export type AgentTile = {id: string; slug: string | null; name: string; enabled: boolean; calls: RuntimeCall[]; count: number};
export type TopologyGroup = {
    id: string; name: string; kind: 'provider' | 'pipeline' | 'local' | 'unresolved';
    providerKind?: string | null; components?: TopologyCatalog['pipelines'][number]['components'];
    agents: AgentTile[]; calls: RuntimeCall[]; count: number; configured: boolean;
};
export function cloudProviders(catalog: TopologyCatalog) {
    return catalog.providers.filter(p => p.kind !== 'local' && p.full_agent === true);
}
export function routeGroup(route: Pick<Route, 'kind' | 'provider_instance' | 'provider_kind' | 'pipeline_name' | 'mode'>, catalog: TopologyCatalog): string {
    if (route.kind === 'provider' && route.provider_instance) {
        const kind = route.provider_kind ?? catalog.providers.find(p => p.name === route.provider_instance)?.kind;
        return kind === 'local' ? 'local' : 'provider:' + route.provider_instance;
    }
    if (route.kind === 'pipeline' && route.pipeline_name) return route.mode === 'fully_local' ? 'local' : 'pipeline:' + route.pipeline_name;
    return 'unresolved';
}
export function buildTopology(catalog: TopologyCatalog, calls: RuntimeCall[], counts: AgentCount[] = []): TopologyGroup[] {
    const groups = new Map<string, TopologyGroup>();
    const add = (group: TopologyGroup) => { if (!groups.has(group.id)) groups.set(group.id, group); };
    const blank = {agents: [], calls: [], count: 0};
    for (const p of cloudProviders(catalog)) add({...blank, id: 'provider:' + p.name, name: p.name, kind: 'provider', providerKind: p.kind, configured: true});
    for (const p of catalog.pipelines) if (p.mode !== 'fully_local') add({...blank, id: 'pipeline:' + p.name, name: p.name, kind: 'pipeline', components: p.components, configured: true});
    add({...blank, id: 'local', name: 'Fully local agents', kind: 'local', configured: true});
    const append = (id: string, agent: AgentTile) => {
        if (!groups.has(id)) add({...blank, id, name: id === 'unresolved' ? 'Unresolved routes' : id.slice(id.indexOf(':') + 1), kind: id.startsWith('pipeline:') ? 'pipeline' : id.startsWith('provider:') ? 'provider' : 'unresolved', configured: false});
        const group = groups.get(id)!;
        group.agents = [...group.agents, agent];
        group.calls = [...group.calls, ...agent.calls];
        group.count += agent.count;
    };
    const byAgent = new Map<string | null, RuntimeCall[]>();
    for (const call of calls) {
        const key=catalog.agents.some(agent=>agent.slug===call.agent_slug)?call.agent_slug:`call:${call.reference}`;
        byAgent.set(key,[...(byAgent.get(key)??[]),call]);
    }
    for (const agentCalls of byAgent.values()) {
        const slug=agentCalls[0].agent_slug;
        const agent = catalog.agents.find(a => a.slug === slug);
        const routes = new Map<string, RuntimeCall[]>();
        for (const call of agentCalls) {
            // Runtime kinds are authoritative; never repair them from edited config.
            const route = call.effective_route;
            const id = route.kind === 'provider' && route.provider_kind === null ? 'unresolved' : routeGroup(route, catalog);
            routes.set(id, [...(routes.get(id) ?? []), call]);
        }
        for (const [id, rows] of routes) append(id, {id: agent ? agent.slug : `call:${rows[0].reference}`, slug, name: agent?.name ?? rows[0].agent_name ?? 'Unmatched or removed agent', enabled: agent?.enabled ?? true, calls: rows, count: rows.length});
    }
    for (const agent of catalog.agents) if (!byAgent.has(agent.slug)) {
        const count = counts.find(c => c.agent_slug === agent.slug)?.count ?? 0;
        append(count > 0 ? 'unresolved' : routeGroup({...agent.route, provider_kind: null}, catalog), {id: agent.slug, slug: agent.slug, name: agent.name, enabled: agent.enabled, calls: [], count});
    }
    // Exact counts can exceed the bounded reference sample. Keep the remainder
    // unresolved rather than assigning unobserved calls to a configured route.
    for (const count of counts) if (calls.some(call=>call.agent_slug===count.agent_slug)) {
        const missing = Math.max(0, count.count - calls.filter(call=>call.agent_slug===count.agent_slug).length);
        const agent = catalog.agents.find(a => a.slug === count.agent_slug);
        if (missing) append('unresolved', {id: count.agent_slug ?? 'unmatched', slug: count.agent_slug, name: agent?.name ?? count.agent_name ?? 'Unmatched or removed agent', enabled: agent?.enabled ?? true, calls: [], count: missing});
    }
    for (const count of counts) if (count.count > 0 && !calls.some(call=>call.agent_slug===count.agent_slug) && !catalog.agents.some(a => a.slug === count.agent_slug)) append('unresolved', {id: count.agent_slug ?? 'unmatched', slug: count.agent_slug, name: count.agent_name ?? 'Unmatched or removed agent', enabled: true, calls: [], count: count.count});
    return [...groups.values()];
}
export function visibleGroups(groups: TopologyGroup[], hidden: string[], sharedLocal: boolean) {
    return groups.filter(g => !hidden.includes(g.id) || g.count > 0 || (g.id === 'local' && sharedLocal));
}
export function selectedStillPresent(selected: string | null, calls: RuntimeCall[], fresh: boolean, truncated: boolean) {
    return selected && fresh && !truncated && !calls.some(call => call.reference === selected) ? null : selected;
}
export function callDuration(start: string | null, now = Date.now()) {
    const timestamp = start ? Date.parse(start) : NaN;
    if (!Number.isFinite(timestamp)) return 'Duration unavailable';
    const seconds = Math.max(0, Math.floor((now - timestamp) / 1000));
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}
