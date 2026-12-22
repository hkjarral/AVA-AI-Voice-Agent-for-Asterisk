import axios from 'axios';
import yaml from 'js-yaml';
import {getCachedConfig, loadConfigYaml, type ConfigYaml} from '../utils/configCache';
import {sanitizeConfigForSave} from '../utils/configSanitizers';
import {settingsSaveResult, type SettingsResponse} from './settingsSaveResult';
import {useSettingsForm} from './useSettingsForm';

export function useYamlSettings(onSaved: (data: SettingsResponse) => void | Promise<void>, validate?: (value: ConfigYaml['config']) => boolean) {
    const form = useSettingsForm<ConfigYaml>({
        initial: () => getCachedConfig() ?? undefined,
        load: () => loadConfigYaml(),
        invalidate: ['providers', 'pipelines', 'tools', 'agents', 'changes', 'home'],
        canSave: value => !value.yamlError && (validate?.(value.config) ?? true),
        save: async value => {
            const response = await axios.post<SettingsResponse>('/api/config/yaml', {
                content: yaml.dump(sanitizeConfigForSave(value.config)),
                form_save: true,
            });
            await onSaved(response.data);
            return settingsSaveResult(response.data);
        },
    });
    const setConfig = (config: ConfigYaml['config']) => form.setValue(previous => ({...previous, config}));
    return {form, config: form.value?.config ?? {}, yamlError: form.value?.yamlError, setConfig};
}
