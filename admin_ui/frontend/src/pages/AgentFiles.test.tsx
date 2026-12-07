// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter,Route,Routes} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import AgentsPage from './AgentsPage';
import AgentEditorPage from './AgentEditorPage';
import {ConfirmDialogProvider} from '../hooks/useConfirmDialog';
vi.mock('../lib/uiPreferences', () => ({ useUiPreferences: () => ({ preferences: {}, loading: false, error: '', saving: false, save: async () => true, retry: () => {} }) }));
vi.mock('axios');
const etag='"'+'a'.repeat(64)+'"';
const agent={slug:'desk',display_name:'Front desk',provider:'local',prompt:'Welcome',is_active:1,is_default:1,is_operator_managed:0};
beforeEach(()=>{
    vi.resetAllMocks();
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/agents'?[agent]:url==='/api/agents/desk'?agent:
        url.endsWith('/yaml')?{content:'providers: {local: {type: full}}'}:url.includes('/stats-batch')?[]:url.includes('/distribution')?{agents:[]}:{tools:[]}}));
    vi.mocked(axios.post).mockResolvedValue({data:{reply:'',greeting:'Saved greeting',would_call:[],trace:[],total_ms:1,engine:{provider:'local',model:'fixture',mode:'native_text'},notes:[]}});
});
function view(path:string) {
    return render(<ConfirmDialogProvider><MemoryRouter initialEntries={[path]}><Routes>
        <Route path="/agents" element={<AgentsPage/>}/><Route path="/agents/:slug/edit" element={<AgentEditorPage/>}/>
    </Routes></MemoryRouter></ConfirmDialogProvider>);
}

const portable = {format:'ava-agent',format_version:1,agent:{display_name:'Front desk'}};
const preview = {display_name:'Front desk (imported)',slug:'desk-imported',engine:{kind:'provider',name:'local'},settings:{voice:null,greeting:null,prompt:null,tools:[],advanced:{}},missing_engine:false,missing_tools:['clock'],is_active:false};

it.each(['/agents','/agents/desk/edit'])('downloads a server-projected agent from %s',async path=>{
    const projection = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async (...args)=>args[0].endsWith('/export')?{data:portable}:projection(...args));
    const download=vi.spyOn(HTMLAnchorElement.prototype,'click').mockImplementation(()=>{});
    const originalURL=window.URL;
    class DownloadURL extends originalURL {
        static createObjectURL(){return 'blob:agent-fixture';}
        static revokeObjectURL(){}
    }
    vi.stubGlobal('URL',DownloadURL);
    try {
        view(path);
        if (path === '/agents') fireEvent.click(await screen.findByText('⋯'));
        fireEvent.click(await screen.findByRole('button',{name:'Export Front desk'}));
        await waitFor(()=>expect(download).toHaveBeenCalledOnce());
        expect(axios.get).toHaveBeenCalledWith('/api/agents/desk/export',expect.anything());
    } finally {download.mockRestore();vi.unstubAllGlobals();}
});

it('inspects in the Agents page, confirms separately, and keeps the successful receipt available after refreshing the directory',async()=>{
    vi.mocked(axios.post).mockImplementation(async url=>({data:url.endsWith('/inspect')?preview:{...preview,revision:73},headers:{etag}}));
    view('/agents');
    fireEvent.click(await screen.findByRole('button',{name:'Import agent file'}));
    const dialog=within(screen.getByRole('dialog'));
    const file=new File([JSON.stringify(portable)],'desk.json',{type:'application/json'});
    fireEvent.change(dialog.getByLabelText('Agent file'),{target:{files:[file]}});
    expect(await dialog.findByText('Front desk (imported)')).toBeVisible();
    expect(dialog.getByText('clock')).toBeVisible();
    expect(axios.post).toHaveBeenCalledTimes(1);
    fireEvent.click(dialog.getByRole('button',{name:'Import agent'}));
    expect(await screen.findByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=73');
    expect(axios.post).toHaveBeenCalledWith('/api/agents/import',portable,{headers:{'If-Match':etag}});
});
