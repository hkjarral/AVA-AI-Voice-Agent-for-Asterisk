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

it('displays the effective legacy provider mode and lets the operator choose automatic mode', async () => {
    const previous = mock.config.vad;
    mock.config.vad = { ...previous, vad_mode: 'auto', use_provider_vad: true } as typeof previous;
    try {
        render(<MemoryRouter><ConfirmDialogProvider><Page/></ConfirmDialogProvider></MemoryRouter>);
        const mode = await screen.findByLabelText('VAD Mode');
        expect((mode as HTMLSelectElement).value).toBe('provider');
        fireEvent.change(mode, {target: {value:'auto'}});
        fireEvent.click(screen.getByRole('button', {name:'Save Changes'}));
        await waitFor(() => expect(mock.post).toHaveBeenCalledWith('/api/config/yaml', expect.anything()));
        const last = mock.post.mock.calls[mock.post.mock.calls.length - 1] as unknown as [string, {content:string}];
        expect(last[1].content).toContain('vad_mode: auto');
        expect(last[1].content).not.toContain('use_provider_vad');
    } finally {
        mock.config.vad = previous;
    }
});
