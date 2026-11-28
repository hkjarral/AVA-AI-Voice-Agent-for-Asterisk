// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {expect,it,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';
import snapshot from '../__payloads__/TransportPage.json';
import Page from './TransportPage';

const mock = vi.hoisted(()=>({post:vi.fn(async()=>({data:{apply_plan:[]}})), config:{audio_transport:'audiosocket', asterisk:{ws_ping_interval_sec:10}}}));
vi.mock('axios',()=>({default:{post:mock.post, get:vi.fn(async(url:string)=>{if(url==='/api/system/transport-status')throw new Error('Unavailable');return {data:{}};})}}));
vi.mock('../../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config,yamlError:null}),
    loadConfigYaml:async()=>({config:mock.config,yamlError:null})}));
vi.mock('../../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:async()=>{}})}));

it('sends the original YAML body after editing the ARI keepalive interval',async()=>{
    render(<MemoryRouter><ConfirmDialogProvider><Page/></ConfirmDialogProvider></MemoryRouter>);
    const input=await screen.findByLabelText('ARI Ping Interval (seconds)');
    fireEvent.change(input,{target:{value:'22'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(mock.post).toHaveBeenCalledWith(snapshot.endpoint,snapshot.body));
});
