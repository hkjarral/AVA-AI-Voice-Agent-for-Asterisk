// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,within} from '@testing-library/react';
import {MemoryRouter,Route,Routes} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import AgentsPage from './AgentsPage';
import AgentEditorPage from './AgentEditorPage';
import {ConfirmDialogProvider} from '../hooks/useConfirmDialog';
vi.mock('../lib/uiPreferences', () => ({ useUiPreferences: () => ({ preferences: {}, loading: false, error: '', saving: false, save: async () => true, retry: () => {} }) }));
vi.mock('axios');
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
it.each(['/agents','/agents/desk/edit'])('opens a typed conversation with the saved agent from %s',async path=>{
    view(path);fireEvent.click(await screen.findByRole('button',{name:'Test saved agent Front desk'}));
    expect(await within(screen.getByRole('dialog')).findByText('Saved greeting')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/agents/desk/test/turn',{route:null,messages:[]},expect.anything());
    fireEvent.keyDown(document,{key:'Escape'});
    expect(screen.queryByRole('dialog')).toBeNull();
});
