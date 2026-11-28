// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import {toast} from 'sonner';
import { ConfirmDialogProvider } from '../hooks/useConfirmDialog';
import AgentEditorPage from './AgentEditorPage';
import SettingsNavigationGuard from '../components/SettingsNavigationGuard';

vi.mock('axios');
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), custom: vi.fn() } }));
beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/agents/sales'
        ? { slug: 'sales', display_name: 'Sales', provider: 'p', prompt: 'Keep', is_active: 1, is_default: 1 }
        : String(url).endsWith('/yaml') ? { content: 'providers: {}' } : { tools: [], providers: [] } }));
});

it('protects browser Back with keep-editing and discard flows', async () => {
    const router = createMemoryRouter([
        { path: '/agents', element: <p>Agents overview</p> },
        { path: '/agents/:slug/edit', element: <><SettingsNavigationGuard/><AgentEditorPage /></> },
    ], { initialEntries: ['/agents', '/agents/sales/edit'], initialIndex: 1 });
    render(<ConfirmDialogProvider><RouterProvider router={router} /></ConfirmDialogProvider>);
    await screen.findByDisplayValue('Sales');
    await userEvent.click(screen.getByRole('button', { name: 'Female' }));
    void router.navigate(-1);
    await userEvent.click(await screen.findByRole('button', { name: 'Keep editing' }));
    expect(screen.getByDisplayValue('Sales')).toBeInTheDocument();
    void router.navigate(-1);
    await userEvent.click(await screen.findByRole('button', { name: 'Discard changes' }));
    await waitFor(() => expect(screen.getByText('Agents overview')).toBeInTheDocument());
    expect(axios.patch).not.toHaveBeenCalled();
});

it('opens the canonical edit route after creating and records a subsequent edit with PATCH', async () => {
    const row = {slug: 'front_desk', display_name: 'Front desk', provider: 'managed', prompt: 'Keep', is_active: 1};
    let finishCanonical!: (response: {data: typeof row}) => void;
    const canonical = new Promise<{data: typeof row}>(resolve => {finishCanonical=resolve;});
    vi.mocked(axios.get).mockImplementation(async url => String(url).endsWith('/front_desk') ? canonical : {data:
        String(url).endsWith('/yaml') ? {content: 'providers:\n  managed:\n    type: elevenlabs_agent\n'} : {tools:[], providers:[]}});
    const receipt = (rev: number) => ({revisions: [{rev, target: 'agent:front_desk'}]});
    vi.mocked(axios.post).mockResolvedValue({data:{...row,save_receipt:receipt(31)}});
    vi.mocked(axios.patch).mockResolvedValue({data:{...row,avatar_preset:'female',save_receipt:receipt(32)}});
    const element = <><SettingsNavigationGuard/><AgentEditorPage/></>;
    const router = createMemoryRouter([{path:'/agents/new',element},{path:'/agents/:slug/edit',element}],{initialEntries:['/agents/new']});
    render(<ConfirmDialogProvider><RouterProvider router={router}/></ConfirmDialogProvider>);
    fireEvent.change(await screen.findByLabelText('Display Name'),{target:{value:'Front desk'}});
    const provider = await screen.findByRole('option',{name:/managed/});
    fireEvent.change(provider.parentElement!,{target:{value:'provider:managed'}});
    fireEvent.keyDown(window,{key:'s',ctrlKey:true});
    await waitFor(()=>expect(router.state.location.pathname).toBe('/agents/front_desk/edit'));
    await waitFor(()=>expect(toast.custom).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('link',{name:'Recorded in Change History'})).toBeNull();
    expect(await screen.findByRole('status')).toHaveTextContent('Loading agent settings');
    expect(screen.queryByRole('button',{name:'Save Changes'})).toBeNull();
    await act(async()=>{finishCanonical({data:row});});
    await screen.findByRole('heading',{name:/^Front desk\b/});
    await userEvent.click(screen.getByRole('button',{name:'Female'}));
    await waitFor(()=>expect(screen.getByRole('button',{name:'Female'})).toHaveAttribute('aria-pressed','true'));
    await userEvent.click(await screen.findByRole('button',{name:'Reset'}));
    await waitFor(()=>expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled());
    expect(screen.getByRole('button',{name:'Female'})).toHaveAttribute('aria-pressed','false');
    await userEvent.click(screen.getByRole('button',{name:'Female'}));
    await waitFor(()=>expect(screen.getByRole('button',{name:'Save Changes'})).toBeEnabled());
    await userEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(toast.custom).toHaveBeenCalledTimes(2));
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(axios.patch).toHaveBeenCalledWith('/api/agents/front_desk',{avatar_preset:'female'});
});
