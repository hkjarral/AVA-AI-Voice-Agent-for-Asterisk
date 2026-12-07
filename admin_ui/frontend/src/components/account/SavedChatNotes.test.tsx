// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import SavedChatNotes from './SavedChatNotes';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it('loads notes on request and confirms deletion of the stable note number', async () => {
    vi.mocked(axios.get).mockResolvedValueOnce({data:[{id:7,text:'Check Thursday pickups'}]}).mockResolvedValueOnce({data:[]});
    vi.mocked(axios.delete).mockResolvedValue({});
    render(<SavedChatNotes/>);
    expect(axios.get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Show my saved notes'}));
    expect(await screen.findByText('Check Thursday pickups')).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Delete note 7'}));
    fireEvent.click(screen.getByRole('button',{name:'Cancel'}));
    expect(axios.delete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Delete note 7'}));
    fireEvent.click(screen.getByRole('button',{name:'Confirm deletion'}));
    await waitFor(()=>expect(axios.delete).toHaveBeenCalledWith('/api/chat/me/notes/7',expect.anything()));
    expect(await screen.findByText('You have no saved notes.')).toBeVisible();
});

it('offers a fresh list after a failed request and clears visible text when hidden',async()=>{
    vi.mocked(axios.get).mockRejectedValueOnce(new Error()).mockResolvedValueOnce({data:[{id:1,text:'Dispatch note'}]});
    render(<SavedChatNotes/>);
    fireEvent.click(screen.getByRole('button',{name:'Show my saved notes'}));
    expect(await screen.findByRole('alert')).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Refresh notes'}));
    expect(await screen.findByText('Dispatch note')).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Hide my saved notes'}));
    expect(screen.queryByText('Dispatch note')).not.toBeInTheDocument();
});
