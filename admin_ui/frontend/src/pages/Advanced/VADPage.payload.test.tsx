// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {expect,it,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';
import snapshot from '../__payloads__/VADPage.json';
import Page from './VADPage';

const mock = vi.hoisted(()=>({post:vi.fn(async()=>({data:{apply_plan:[]}})), config:{vad: {enhanced_enabled:true, energy_threshold:1000}}}));
vi.mock('axios',()=>({default:{post:mock.post}}));
vi.mock('../../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config,yamlError:null}),
    loadConfigYaml:async()=>({config:mock.config,yamlError:null})}));
vi.mock('../../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:async()=>{}})}));

it('sends the original YAML body after editing the threshold',async()=>{
    render(<MemoryRouter><ConfirmDialogProvider><Page/></ConfirmDialogProvider></MemoryRouter>);
    const input=await screen.findByLabelText('Energy Threshold (RMS)');
    fireEvent.change(input,{target:{value:'1900'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(mock.post).toHaveBeenCalledWith(snapshot.endpoint,snapshot.body));
});
