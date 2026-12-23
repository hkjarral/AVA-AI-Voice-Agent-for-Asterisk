import axios from 'axios';
import yaml from 'js-yaml';
import {getCachedConfig, loadConfigYaml, type ConfigYaml} from '../utils/configCache';
import {sanitizeConfigForSave} from '../utils/configSanitizers';
import {settingsSaveResult, type SettingsResponse} from './settingsSaveResult';
import {useSettingsForm} from './useSettingsForm';

/** What was switched on in MCP since the form loaded: the backend keeps anything else that is off, off. */
function mcpSwitchedOn(saved: ConfigYaml['config'] | undefined, next: ConfigYaml['config']) {
    const servers = next.mcp?.servers ?? {}, before = saved?.mcp?.servers ?? {};
    const on = (server: any) => !!server && server.enabled !== false;
    const ids = Object.keys(servers).filter(id => on(servers[id]) && !on(before[id]));
    return {
        ...(ids.length > 0 && {mcp_servers_switched_on: ids}),
        ...(next.mcp?.enabled && !saved?.mcp?.enabled && {mcp_switched_on: true}),
    };
}

export function useYamlSettings(onSaved: (data: SettingsResponse) => void | Promise<void>, validate?: (value: ConfigYaml['config']) => boolean) {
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
            await onSaved(response.data);
            return settingsSaveResult(response.data);
        },
    });
    const setConfig = (config: ConfigYaml['config']) => form.setValue(previous => ({...previous, config}));
    return {form, config: form.value?.config ?? {}, yamlError: form.value?.yamlError, setConfig};
}
