// @vitest-environment jsdom
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach, expect, it, vi} from 'vitest';
import axios from 'axios';
import {UpgradeFirstStart} from './UpgradeFirstStart';
vi.mock('axios', () => ({default:{get:vi.fn(), post:vi.fn()}}));
beforeEach(() => vi.resetAllMocks());
it('shows advisory checks and saves acknowledgement without running an update', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{required:true,title:'You already updated straight to 8.0', detail:'7.7.7 preparation could not be verified. Calls keep working.',items:[{label:'Agents and settings',href:'/agents'}],help:'https://example.invalid/upgrade'}});
    vi.mocked(axios.post).mockResolvedValue({data:{required:false,acknowledged:true}});
    render(<MemoryRouter><UpgradeFirstStart/></MemoryRouter>);
    expect(await screen.findByText(/Calls keep working/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Mark as checked'}));
    await waitFor(() => expect(screen.queryByRole('note')).toBeNull());
    expect(axios.post).toHaveBeenCalledExactlyOnceWith('/api/system/upgrade-first-start/acknowledge');
});
it('does not display a warning for a recognized prepared upgrade', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{required:false}});
    render(<MemoryRouter><UpgradeFirstStart/></MemoryRouter>);
    await waitFor(() => expect(axios.get).toHaveBeenCalledOnce());
    expect(screen.queryByRole('note')).toBeNull();
});
it('keeps the checklist actionable when acknowledgement fails', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{required:true,title:'You already updated straight to 8.0'}});
    vi.mocked(axios.post).mockRejectedValue(new Error('private fixture'));
    render(<MemoryRouter><UpgradeFirstStart/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Mark as checked'}));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.queryByText('private fixture')).toBeNull();
});
