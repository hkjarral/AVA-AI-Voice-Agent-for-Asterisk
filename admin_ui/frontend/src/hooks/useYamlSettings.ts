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
        // An edit made during the save builds on the submitted document, so keep comparing with that one.
        acceptedValue: submitted => (shown.current === submitted && accepted.current) || submitted,
    });
    shown.current = form.value;
    const setConfig = (config: ConfigYaml['config']) => form.setValue(previous => ({...previous, config}));
    return {form, config: form.value?.config ?? {}, yamlError: form.value?.yamlError, setConfig};
}
