// @vitest-environment jsdom
import {render} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {ProviderSettingsSections,type ProviderSettingsTab} from './ProviderSettingsSections';
import OpenAIRealtimeProviderForm from './OpenAIRealtimeProviderForm';
import GoogleLiveProviderForm from './GoogleLiveProviderForm';
import GrokProviderForm from './GrokProviderForm';
import DeepgramProviderForm from './DeepgramProviderForm';
import LocalProviderForm from './LocalProviderForm';
import OpenAIProviderForm from './OpenAIProviderForm';
import AzureProviderForm from './AzureProviderForm';
import ElevenLabsProviderForm from './ElevenLabsProviderForm';
import TelnyxProviderForm from './TelnyxProviderForm';
import OllamaProviderForm from './OllamaProviderForm';
import GenericProviderForm from './GenericProviderForm';
vi.mock('axios');
vi.mock('../../../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:vi.fn().mockResolvedValue(true)})}));
beforeEach(()=>{vi.mocked(axios.get).mockResolvedValue({data:{}});});
const fixtures=[['openai_realtime',OpenAIRealtimeProviderForm],['google_live',GoogleLiveProviderForm],['grok',GrokProviderForm],['deepgram',DeepgramProviderForm],['local',LocalProviderForm],['openai',OpenAIProviderForm],['azure',AzureProviderForm],['elevenlabs',ElevenLabsProviderForm],['telnyx',TelnyxProviderForm],['ollama',OllamaProviderForm],['custom_llm',GenericProviderForm]] as const;
it.each(fixtures)('retains every %s control mounted and reachable across four sections',(name,Form)=>{
 const props={config:{name,type:name==='custom_llm'?'openai':name,enabled:true,response_modalities:'audio',capabilities:name==='custom_llm'?['llm']:['stt','llm','tts']},onChange:vi.fn()};
 const view=(tab:ProviderSettingsTab|'all')=><MemoryRouter><ProviderSettingsSections settingsTab={tab}><Form {...props}/></ProviderSettingsSections></MemoryRouter>;
 const result=render(view('all'));const controls=Array.from(result.container.querySelectorAll('input,select,textarea,button'));
 expect(controls.length).toBeGreaterThan(0);const reachable=new Set<Element>();
 for(const tab of ['connection','models','audio','advanced'] as const){result.rerender(view(tab));expect(Array.from(result.container.querySelectorAll('input,select,textarea,button'))).toEqual(controls);for(const control of controls)if(!control.closest('[hidden]'))reachable.add(control);}
 expect([...reachable].length).toBe(controls.length);
 expect(props.onChange).not.toHaveBeenCalled();
});
