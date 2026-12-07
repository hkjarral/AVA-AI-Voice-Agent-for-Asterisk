// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {expect,it,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';
import snapshot from '../__payloads__/StreamingPage.json';
import Page from './StreamingPage';

const mock = vi.hoisted(()=>({post:vi.fn(async()=>({data:{apply_plan:[]}})), config:{streaming: {chunk_size_ms:20}}}));
vi.mock('axios',()=>({default:{post:mock.post}}));
vi.mock('../../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config,yamlError:null}),
    loadConfigYaml:async()=>({config:mock.config,yamlError:null})}));
vi.mock('../../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:async()=>{}})}));

it('sends the original YAML body after editing the chunk size',async()=>{
    render(<MemoryRouter><ConfirmDialogProvider><Page/></ConfirmDialogProvider></MemoryRouter>);
    const input=await screen.findByLabelText('Chunk Size (ms)');
    fireEvent.change(input,{target:{value:'40'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(mock.post).toHaveBeenCalledWith(snapshot.endpoint,snapshot.body));
});
