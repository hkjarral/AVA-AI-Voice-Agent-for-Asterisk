import axios from 'axios';
import yaml from 'js-yaml';
import {getCachedConfig, loadConfigYaml, type ConfigYaml} from '../utils/configCache';
import {sanitizeConfigForSave} from '../utils/configSanitizers';
import {settingsSaveResult, type SettingsResponse} from './settingsSaveResult';
import {useSettingsForm} from './useSettingsForm';

/** MCP servers switched on, or added switched on, since the form loaded: the server keeps any other disabled one off. */
function mcpServersSwitchedOn(saved: ConfigYaml['config'] | undefined, next: ConfigYaml['config']): string[] {
    const servers = next.mcp?.servers ?? {}, before = saved?.mcp?.servers ?? {};
    const on = (server: any) => !!server && server.enabled !== false;
    return Object.keys(servers).filter(id => on(servers[id]) && !on(before[id]));
}

export function useYamlSettings(onSaved: (data: SettingsResponse) => void | Promise<void>, validate?: (value: ConfigYaml['config']) => boolean) {
    const form = useSettingsForm<ConfigYaml>({
        initial: () => getCachedConfig() ?? undefined,
        load: () => loadConfigYaml(),
        invalidate: ['providers', 'pipelines', 'tools', 'agents', 'changes', 'home'],
        canSave: value => !value.yamlError && (validate?.(value.config) ?? true),
        save: async value => {
            const switchedOn = mcpServersSwitchedOn(form.savedValue?.config, value.config);
            const response = await axios.post<SettingsResponse>('/api/config/yaml', {
                content: yaml.dump(sanitizeConfigForSave(value.config)),
                form_save: true,
                ...(switchedOn.length > 0 && {mcp_servers_switched_on: switchedOn}),
            });
            await onSaved(response.data);
            return settingsSaveResult(response.data);
        },
    });
    const setConfig = (config: ConfigYaml['config']) => form.setValue(previous => ({...previous, config}));
    return {form, config: form.value?.config ?? {}, yamlError: form.value?.yamlError, setConfig};
}
