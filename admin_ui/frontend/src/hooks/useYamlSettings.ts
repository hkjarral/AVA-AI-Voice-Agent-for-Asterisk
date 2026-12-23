import axios from 'axios';
import {useRef} from 'react';
import yaml from 'js-yaml';
import {getCachedConfig, loadConfigYaml, type ConfigYaml} from '../utils/configCache';
import {sanitizeConfigForSave} from '../utils/configSanitizers';
import {settingsSaveResult, type SettingsResponse} from './settingsSaveResult';
import {useSettingsForm} from './useSettingsForm';

/** What was switched on in MCP since the form loaded: the backend keeps anything else that is off, off.
 *  A switch sets exactly true; a saved "false" or ${VAR} may be off, so replacing it counts. */
function mcpSwitchedOn(saved: ConfigYaml['config'] | undefined, next: ConfigYaml['config']) {
    const servers = next.mcp?.servers ?? {}, before = saved?.mcp?.servers ?? {};
    const ids = Object.keys(servers).filter(id => Object.prototype.hasOwnProperty.call(before, id)
        ? servers[id]?.enabled === true && (before[id]?.enabled ?? true) !== true
        : servers[id]?.enabled !== false);
    return {
        ...(ids.length > 0 && {mcp_servers_switched_on: ids}),
        ...(next.mcp?.enabled === true && saved?.mcp?.enabled !== true && {mcp_switched_on: true}),
    };
}

/** config with the MCP on/off states the backend kept, except those changed since it was submitted. */
function withKeptSwitches(config: ConfigYaml['config'], submitted: ConfigYaml['config'], kept: ConfigYaml['config']) {
    if (!config.mcp) return config;
    const own = (servers: any, id: string) => Object.prototype.hasOwnProperty.call(servers ?? {}, id) ? servers[id] : undefined;
    const keep = (now: any, sent: any, got: any, unset: boolean) =>
        now && sent && got && now.enabled === sent.enabled && now.enabled !== got.enabled ? {...now, enabled: got.enabled ?? unset} : now;
    const mcp = keep(config.mcp, submitted.mcp, kept.mcp, false);
    return {...config, mcp: {...mcp, ...(mcp.servers && {servers: Object.fromEntries(Object.entries(mcp.servers).map(([id, server]) =>
        [id, keep(server, own(submitted.mcp?.servers, id), own(kept.mcp?.servers, id), true)]))})}};
}

export function useYamlSettings(onSaved: (data: SettingsResponse) => void | Promise<void>, validate?: (value: ConfigYaml['config']) => boolean) {
    const shown = useRef<ConfigYaml | undefined>(undefined);
    const accepted = useRef<ConfigYaml | undefined>(undefined);
    const form = useSettingsForm<ConfigYaml>({
        initial: () => getCachedConfig() ?? undefined,
        load: () => loadConfigYaml(),
        invalidate: ['providers', 'pipelines', 'tools', 'agents', 'changes', 'home'],
        canSave: value => !value.yamlError && (validate?.(value.config) ?? true),
        save: async value => {
            const switchedOn = mcpSwitchedOn(form.savedValue?.config, value.config);
            const response = await axios.post<SettingsResponse>('/api/config/yaml', {
                content: yaml.dump(sanitizeConfigForSave(value.config)),
                form_save: true,
                ...switchedOn,
            });
            // The backend may have kept some saved settings: show those. If this fails, the submitted ones stay.
            accepted.current = await loadConfigYaml(true).catch(() => undefined);
            await onSaved(response.data);
            return settingsSaveResult(response.data);
        },
        // An edit made during the save builds on the submitted document, so keep comparing with that one,
        // but with the MCP switches the backend kept: the next save must see them as they are.
        acceptedValue: submitted => {
            const kept = accepted.current;
            if (!kept) return submitted;
            if (shown.current === submitted) return kept;
            if (kept.yamlError) return submitted;
            form.setValue(now => ({...now, config: withKeptSwitches(now.config, submitted.config, kept.config)}));
            return {...submitted, config: withKeptSwitches(submitted.config, submitted.config, kept.config)};
        },
    });
    shown.current = form.value;
    const setConfig = (config: ConfigYaml['config']) => form.setValue(previous => ({...previous, config}));
    return {form, config: form.value?.config ?? {}, yamlError: form.value?.yamlError, setConfig};
}
