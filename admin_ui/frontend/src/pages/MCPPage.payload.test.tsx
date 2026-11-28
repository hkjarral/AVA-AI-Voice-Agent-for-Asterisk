// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {expect,it,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {ConfirmDialogProvider} from '../hooks/useConfirmDialog';
import snapshot from './__payloads__/MCPPage.json';
import Page from './MCPPage';

const mock = vi.hoisted(()=>({post:vi.fn(async()=>({data:{apply_plan:[]}})), config:{mcp: {enabled:false}}}));
vi.mock('axios',()=>({default:{post:mock.post,get:vi.fn(async()=>({data:{}}))}}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:mock.config,yamlError:null}),
    loadConfigYaml:async()=>({config:mock.config,yamlError:null})}));
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:async()=>{}})}));

it('sends the original YAML body after editing MCP enablement',async()=>{
    render(<MemoryRouter><ConfirmDialogProvider><Page/></ConfirmDialogProvider></MemoryRouter>);
    const input=await screen.findByRole('checkbox', { name: 'Enable MCP' });
    const clientGuide=screen.getByText('How to connect an MCP tool server',{selector:'summary'}).closest('details');
    expect(clientGuide?.querySelectorAll('li').length).toBeGreaterThanOrEqual(6);
    expect(clientGuide?.textContent).toContain('Streamable HTTP');
    expect(clientGuide?.textContent).toContain('Test');
    fireEvent.click(input);
    fireEvent.click(screen.getByRole('button',{name:/Save Changes|Save & Reload/}));
    await waitFor(()=>expect(mock.post).toHaveBeenCalledWith(snapshot.endpoint,snapshot.body));
    await waitFor(()=>expect(mock.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/reload'));
});
