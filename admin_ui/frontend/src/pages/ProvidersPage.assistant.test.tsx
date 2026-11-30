// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import yaml from 'js-yaml';
import { beforeEach, expect, it, vi } from 'vitest';
import ProvidersPage from './ProvidersPage';
import { hasPendingSettings } from '../hooks/settingsNavigation';
vi.mock('../auth/AuthContext',()=>({useAuth:()=>({user:null,token:null})}));

const f=vi.hoisted(()=>({config:{} as Record<string,any>,read:vi.fn(),confirm:vi.fn()}));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:f.confirm})}));
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:f.config}),loadConfigYaml:f.read}));
beforeEach(()=>{
    vi.resetAllMocks();
    // The assistant write must not infer capabilities or normalize unrelated providers.
    f.config={providers:{example_llm:{type:'openai',enabled:true},legacy_stt:{type:'openai',enabled:true}},custom:{keep:'untouched'},pipelines:{legacy:{tools:['transfer']}} };
    f.read.mockImplementation(async()=>({config:f.config,yamlError:null}));
    f.confirm.mockResolvedValue(true);
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/assistant/status'?{enabled:false,provider:null,providers:['example_llm']}: {}}));
    vi.mocked(axios.post).mockResolvedValue({data:{save_receipt:{revisions:[{rev:82,target:'yaml',apply_plan:{steps:[{method:'restart',service:'ai_engine',waits_for_calls:true}]}}]}}});
});
async function open() {
    render(<MemoryRouter initialEntries={['/providers?tab=modular']}><ProvidersPage/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Ask AVA settings'}));
    const d=await screen.findByRole('dialog',{name:'Ask AVA settings'});
    const checkbox=await within(d).findByRole('checkbox',{name:'Enable Ask AVA'});
    return {d,checkbox,field:within(d).getByRole('combobox',{name:'Text provider'}),save:within(d).getByRole('button',{name:'Save Changes'})};
}
it('requires a deliberate provider choice and opt-in confirmation, then records only the assistant selection on Ctrl+S',async()=>{
    f.config.operator_assistant={business_profile:{bot_name:'Pip'}};
    const {checkbox,field,save}=await open();
    expect(document.querySelectorAll('[data-settings-save]')).toHaveLength(1);
    expect(save).toBeDisabled();fireEvent.click(checkbox);
    expect(field).toHaveValue('');expect(save).toBeDisabled();
    fireEvent.change(field,{target:{value:'example_llm'}});
    expect(hasPendingSettings()).toBe(true);
    f.confirm.mockResolvedValueOnce(false);
    fireEvent.click(save);
    await waitFor(()=>expect(f.confirm).toHaveBeenCalledWith(expect.objectContaining({description:expect.stringMatching(/example_llm.*questions.*transcripts/i)})));
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(axios.post).toHaveBeenCalledTimes(1));
    const [url,body]=vi.mocked(axios.post).mock.calls[0];
    expect(url).toBe('/api/config/yaml');
    expect(yaml.load((body as {content:string}).content)).toEqual({...f.config,operator_assistant:{business_profile:{bot_name:'Pip'},enabled:true,provider:'example_llm'}});
    expect(await screen.findByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=82');
    // The receipt is a toast that fades in once mounted; wait for it rather than racing a slow runner.
    await waitFor(()=>expect(screen.getByText('Saved · Restart needed, waits for active calls')).toBeVisible());
    expect(hasPendingSettings()).toBe(false);
});
it('resets and confirms discarding assistant edits independently of provider editing',async()=>{
    const {d,checkbox,field}=await open();fireEvent.click(checkbox);fireEvent.change(field,{target:{value:'example_llm'}});
    fireEvent.click(within(d).getByRole('button',{name:'Reset'}));expect(checkbox).not.toBeChecked();expect(hasPendingSettings()).toBe(false);
    fireEvent.click(checkbox);f.confirm.mockResolvedValueOnce(false);
    fireEvent.click(within(d).getByRole('button',{name:'Close'}));await waitFor(()=>expect(f.confirm).toHaveBeenCalled());
    expect(checkbox).toBeChecked();fireEvent.click(within(d).getByRole('button',{name:'Close'}));
    await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull());
    expect(hasPendingSettings()).toBe(false);
    fireEvent.click(screen.getByRole('button',{name:'Settings for example_llm'}));
    expect(document.querySelectorAll('[data-settings-save]')).toHaveLength(1);
    expect(axios.post).not.toHaveBeenCalled();
});
it('keeps the reviewed assistant selection when an independent YAML edit prevents saving',async()=>{
    const {checkbox,field,save}=await open();fireEvent.click(checkbox);fireEvent.change(field,{target:{value:'example_llm'}});
    f.config={...f.config,operator_note:'an independent update'};fireEvent.click(save);
    expect(await screen.findByRole('alert')).toHaveTextContent(/configuration changed/i);
    expect(field).toHaveValue('example_llm');expect(save).toBeEnabled();expect(axios.post).not.toHaveBeenCalled();
});
