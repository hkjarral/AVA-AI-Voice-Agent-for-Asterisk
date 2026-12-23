import axios from 'axios';
import {useEffect,useRef,useState} from 'react';
import yaml from 'js-yaml';
import {useQuery, useQueryStore} from '../lib/query';
import {loadConfigYaml} from '../utils/configCache';
import {sanitizeConfigForSave, type ConfigSaveOptions} from '../utils/configSanitizers';
import {equalSettings} from './useSettingsForm';
import {settingsSaveResult, type SettingsResponse} from './settingsSaveResult';

const related = ['providers','pipelines','tools','agents','changes','home'];

/** The YAML API replaces the whole document. Check the document used to prepare each change. */
export function useResourceConfig(kind: 'providers' | 'pipelines') {
    const store = useQueryStore();
    const mounted = useRef(false);
    const pending = useRef(false);
    const [writing,setWriting] = useState(false);
    useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);
    const query = useQuery(kind + '/configuration', () => loadConfigYaml(true));
    async function checkedWrite(next: unknown, expected: unknown, options?: ConfigSaveOptions & {preserveAgentText?: boolean}) {
        let current;
        try { current = await loadConfigYaml(true); }
        catch { throw new Error('Could not check the current configuration. Try again.'); }
        if (!mounted.current) throw new Error('The editor has closed.');
        if (current.yamlError || !equalSettings(expected,current.config)) {
            await query.refetch();
            throw new Error('Configuration changed. Reopen the editor and review the current settings.');
        }
        const response = await axios.post<SettingsResponse>('/api/config/yaml', {
            ...(options?.preserveAgentText && {preserve_agent_text:true}),
            content:yaml.dump(sanitizeConfigForSave(next, options)),
            form_save:true,
        });
        const receipt = settingsSaveResult(response.data ?? {});
        store.invalidate(related);
        if (mounted.current) await query.refetch();
        return receipt;
    }
    async function write(next:unknown, expected:unknown, options?: ConfigSaveOptions & {preserveAgentText?: boolean}) {
        if (pending.current) throw new Error('A configuration change is already being saved.');
        pending.current=true;
        setWriting(true);
        try { return await checkedWrite(next,expected,options); }
        finally { pending.current=false; if (mounted.current) setWriting(false); }
    }
    return {query, write, writing};
}
