// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {loadConfigYaml} from '../utils/configCache';
import {TextArea} from '../components/ui/TextArea';
import RawYamlPage from './Advanced/RawYamlPage';
import captured from './__payloads__/RawYamlPage.json';
vi.mock('axios');
vi.mock('@monaco-editor/react',()=>({default:({value,onChange}:{value:string;onChange:(value:string)=>void})=><TextArea aria-label="YAML editor" value={value} onChange={e=>onChange(e.target.value)}/>}));
const confirm=vi.hoisted(()=>vi.fn());
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm})}));
vi.mock('../utils/configCache',()=>({loadConfigYaml:vi.fn()}));
const loaded={content:'settings: {}',config:{settings:{}},yamlError:null};
beforeEach(()=>{vi.clearAllMocks();confirm.mockResolvedValue(true);vi.mocked(loadConfigYaml).mockResolvedValue(loaded);vi.mocked(axios.post).mockRejectedValue({response:{status:503}});});
it.each(['ordinary','repair'] as const)('preserves the exact %s YAML payload',async(kind)=>{
    if(kind==='repair') vi.mocked(loadConfigYaml).mockRejectedValueOnce({response:{status:400,data:{detail:{repair:{revision:captured.repair.repair_revision,content:'',partial:false}}}}});
    render(<MemoryRouter><RawYamlPage/></MemoryRouter>);
    if(kind==='repair') fireEvent.click(await screen.findByRole('button',{name:/repair override/i}));
    fireEvent.change(await screen.findByRole('textbox',{name:'YAML editor'}),{target:{value:captured[kind].content}});
    fireEvent.click(screen.getByRole('button',{name:/save changes/i}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith(captured.endpoint,captured[kind]));
});

it('accepts only remasked YAML after a committed write and displays its revision',async()=>{
    const secret=crypto.randomUUID();
    vi.mocked(loadConfigYaml).mockResolvedValueOnce(loaded).mockResolvedValue({...loaded,content:'api_key: stored-marker'});
    vi.mocked(axios.post).mockResolvedValue({data:{save_receipt:{revisions:[{rev:17,target:'yaml'}]}}});
    render(<MemoryRouter><RawYamlPage/></MemoryRouter>);
    const editor=await screen.findByRole('textbox',{name:'YAML editor'}) as HTMLTextAreaElement;
    fireEvent.change(editor,{target:{value:'api_key: '+secret}});
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(editor.value).toBe('api_key: stored-marker'));
    expect((await screen.findByRole('link',{name:'Recorded in Change History'})).getAttribute('href')).toBe('/changes?rev=17');
});
it('retains a repair draft if keyboard confirmation is declined',async()=>{
    confirm.mockResolvedValueOnce(false);
    vi.mocked(loadConfigYaml).mockRejectedValueOnce({response:{status:400,data:{detail:{repair:{revision:'synthetic',content:'partial: true',partial:true}}}}});
    render(<MemoryRouter><RawYamlPage/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:/repair override/i}));
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(confirm).toHaveBeenCalledTimes(1));
    expect(axios.post).not.toHaveBeenCalled();
    expect((screen.getByRole('textbox',{name:'YAML editor'}) as HTMLTextAreaElement).value).toBe('partial: true');
});
