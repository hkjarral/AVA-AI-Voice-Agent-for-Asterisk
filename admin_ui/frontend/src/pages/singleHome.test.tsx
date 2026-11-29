// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen,fireEvent,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import VADPage from './Advanced/VADPage';
import AsteriskPage from './System/AsteriskPage';
import {ConnectionSettings} from '../components/config/ConnectionSettings';
import {providerKeyFields} from '../components/config/connectionFields';
import EnvPage from './System/EnvPage';
vi.mock('../auth/AuthContext',()=>({useAuth:()=>({token:'synthetic',loading:false})}));


vi.mock('axios');
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:vi.fn()})}));
beforeEach(()=>{vi.resetAllMocks();vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/config/vad/resolved'?{
    transport:'audiosocket',vad_mode:'auto',vad_resolved:[],barge_in_resolved:[],inactivity_overrides:{count:0,total_agents:1,agents:[]},
}:{content:'no_input:\n  initial_timeout_sec: 37\nvad:\n  fallback_enabled: true\n'}}));});
it('keeps inherited inactivity timing visible on VAD and its editor on Agents',async()=>{
    render(<MemoryRouter><VADPage/></MemoryRouter>);
    await screen.findByRole('heading',{name:'Caller inactivity'});
    expect(screen.queryByRole('spinbutton',{name:/Initial Timeout/i})).toBeNull();
    expect(screen.getByRole('link',{name:'Manage caller inactivity on Agents'})).toHaveAttribute('href','/agents');
    expect(screen.getByText(/37 seconds/)).toBeVisible();
    expect(screen.getByText('Initial silence')).toBeVisible();
    expect(screen.getByText(/0 of 1 agents override them/)).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
});

it('edits existing ARI values on Asterisk even when PBX diagnostics are unavailable',async()=>{
    vi.mocked(axios.get).mockImplementation(async path=>{
        if (path==='/api/system/asterisk-status') throw new Error('PBX unavailable');
        return {data:{ASTERISK_HOST:'old-host',ARI_USERNAME:'legacy-admin',ARI_PASSWORD:{set:true},ASTERISK_ARI_PORT:'8088',OPENAI_API_KEY:{set:true}}};
    });
    vi.mocked(axios.post).mockResolvedValue({data:{save_receipt:{revisions:[{rev:31,target:'env'}]}}});
    render(<MemoryRouter><AsteriskPage isAdmin/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Edit ARI connection'}));
    const dialog=await screen.findByRole('dialog',{name:'ARI connection'});
    const host=await within(dialog).findByLabelText('Asterisk Host');
    expect(host).toHaveValue('old-host');
    expect(within(dialog).getByLabelText('ARI Username')).toHaveValue('legacy-admin');
    for(const label of ['Asterisk Host','ARI Port','ARI Username']) expect(within(dialog).getByLabelText(label)).toBeInTheDocument();
    expect(within(dialog).getByRole('button',{name:'Replace ARI Password'})).toBeInTheDocument();
    fireEvent.change(host,{target:{value:'new-host'}});
    fireEvent.click(within(dialog).getByRole('button',{name:'Replace ARI Password'}));
    fireEvent.change(within(dialog).getByLabelText('ARI Password'),{target:{value:'fixture-replacement'}});
    fireEvent.click(within(dialog).getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/env',{ASTERISK_HOST:'new-host',ARI_PASSWORD:'fixture-replacement'}));
    expect(await within(dialog).findByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=31');
    expect(within(dialog).queryByDisplayValue('fixture-replacement')).toBeNull();
});

it('saves a configured provider alias from Providers without resending other shared keys',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{SALES_PROVIDER_CREDENTIAL:{set:true},OPENAI_API_KEY:{set:false}}});
    vi.mocked(axios.post).mockResolvedValue({data:{}});
    const providers={sales:{api_key_env:'SALES_PROVIDER_CREDENTIAL'}};
    render(<MemoryRouter><ConnectionSettings kind="providers" providers={providers}/></MemoryRouter>);
    fireEvent.click(screen.getByRole('button',{name:'Manage provider API keys'}));
    const alias=await screen.findByRole('button',{name:'Replace SALES_PROVIDER_CREDENTIAL'});
    for (const [key, label] of Object.entries(providerKeyFields(providers))) {
        const action = key === 'SALES_PROVIDER_CREDENTIAL' ? 'Replace' : 'Add';
        expect(screen.getByRole('button', {name: action + ' ' + label})).toBeInTheDocument();
    }
    fireEvent.click(alias);
    const input=await screen.findByLabelText('SALES_PROVIDER_CREDENTIAL');
    expect(input).toBeInstanceOf(HTMLInputElement);
    const label=Array.from(document.querySelectorAll('label')).find(label=>label.textContent==='SALES_PROVIDER_CREDENTIAL')!;
    expect(label.control).toBe(input);
    expect(document.querySelectorAll('[id="'+input.id+'"]')).toHaveLength(1);
    fireEvent.change(input,{target:{value:'synthetic-input'}});
    const save=screen.getByRole('button',{name:'Save Changes'});
    await waitFor(()=>{
        expect(input).toBeInTheDocument();
        expect(input).toHaveValue('synthetic-input');
        expect(save).toBeEnabled();
    });
    fireEvent.click(save);
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/env',{SALES_PROVIDER_CREDENTIAL:'synthetic-input'}));
    await screen.findByRole('button',{name:'Replace SALES_PROVIDER_CREDENTIAL'});
});

it('routes each former Environment setting to its single editor and preserves unrelated system controls',async()=>{
    const sharedKeys={
        OPENAI_API_KEY:'OpenAI API Key',DEEPGRAM_API_KEY:'Deepgram API Key',GROQ_API_KEY:'Groq API Key',GOOGLE_API_KEY:'Google API Key',
        TELNYX_API_KEY:'Telnyx API Key',ELEVENLABS_API_KEY:'ElevenLabs API Key',XAI_API_KEY:'xAI API Key',CAMB_API_KEY:'CAMB API Key',
        FISH_AUDIO_API_KEY:'Fish Audio API Key',MINIMAX_API_KEY:'MiniMax API Key',DEEPSEEK_API_KEY:'DeepSeek API Key',
        CARTESIA_API_KEY:'Cartesia API Key',KROKO_API_KEY:'Kroko API Key',KOKORO_API_KEY:'Kokoro API Key',
    };
    const ari={ASTERISK_HOST:'Asterisk Host',ASTERISK_ARI_PORT:'ARI Port',ASTERISK_ARI_USERNAME:'ARI Username',ASTERISK_ARI_PASSWORD:'ARI Password'};
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/config/env' ? {
        ...Object.fromEntries(Object.keys(sharedKeys).map(key=>[key,{set:true}])),ASTERISK_HOST:'existing.test',TZ:'UTC',
        ASTERISK_ARI_USERNAME:'fixture',ASTERISK_ARI_PASSWORD:{set:true},ASTERISK_ARI_PORT:'8088',AST_MEDIA_DIR:'/media-test',
    } : {}}));
    window.history.replaceState(null,'','/env');
    render(<MemoryRouter><EnvPage/></MemoryRouter>);
    await screen.findByLabelText('Stasis App Name');
    for(const [fields,home] of [[sharedKeys,'Providers'],[ari,'Asterisk']] as const) {
        for(const [key,label] of Object.entries(fields)) {
            expect(screen.getByRole('link',{name:label+' — Managed on '+home})).toHaveAttribute('href','/'+home.toLowerCase());
            expect(document.querySelector('input[name="'+key+'"]')).toBeNull();
            expect(screen.queryByRole('button',{name:'Replace '+label})).toBeNull();
        }
    }
    expect(screen.getByLabelText('Media Directory')).toHaveValue('/media-test');
    expect(screen.getByLabelText('Log Level')).toBeEnabled();
    fireEvent.click(screen.getByRole('tab',{name:'System'}));
    expect(await screen.findByLabelText('TZ')).toHaveValue('UTC');
    for(const key of Object.keys(sharedKeys)) expect(screen.queryByLabelText(key)).toBeNull();
    window.history.replaceState(null,'','/env');
});

it('keeps local model format and preamble read-only on Environment, where the base system prompt remains editable',async()=>{
    window.history.replaceState(null,'','/env#local-ai');
    const settings={LOCAL_LLM_CHAT_FORMAT:'custom-format',LOCAL_LLM_VOICE_PREAMBLE:'Keep it concise.',LOCAL_LLM_SYSTEM_PROMPT:'Model base instruction'};
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/config/env' ? settings : {}}));
    vi.mocked(axios.post).mockResolvedValue({data:{}});
    render(<MemoryRouter><EnvPage/></MemoryRouter>);
    const base=await screen.findByRole('textbox',{name:'System Prompt'});
    expect(base).toHaveValue('Model base instruction');
    for (const [label,value] of [['Chat Format','custom-format'],['Voice Preamble','Keep it concise.']]) {
        expect(screen.getByRole('link',{name:label+' — Managed on Models → Runtime'})).toHaveAttribute('href','/models?tab=runtime');
        expect(screen.getByText(value)).toBeVisible();
        expect(screen.queryByLabelText(label)).toBeNull();
    }
    fireEvent.change(base,{target:{value:'Updated model base'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/env',
        {LOCAL_LLM_SYSTEM_PROMPT:'Updated model base',AAVA_OUTBOUND_PBX_TYPE:'freepbx'},expect.anything()));
    window.history.replaceState(null,'','/env');
});

it('excludes prompting credentials from Environment’s generic variable editors',async()=>{
    window.history.replaceState(null,'','/env#system');
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/config/env' ? {
        LOCAL_LLM_CHAT_FORMAT:{set:true},LOCAL_LLM_VOICE_PREAMBLE:{set:true},
    } : {}}));
    render(<MemoryRouter><EnvPage/></MemoryRouter>);
    await screen.findByLabelText('TZ');
    expect(screen.queryByRole('button',{name:'Replace LOCAL_LLM_CHAT_FORMAT'})).toBeNull();
    expect(screen.queryByRole('button',{name:'Replace LOCAL_LLM_VOICE_PREAMBLE'})).toBeNull();
    window.history.replaceState(null,'','/env');
});
