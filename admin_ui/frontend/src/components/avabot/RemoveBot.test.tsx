// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, expect, it, vi} from 'vitest';
import axios from 'axios';
import RemoveBot from './RemoveBot';
vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});

it('defaults to keeping data, describes both boundaries and cancels without a request',()=>{
    render(<RemoveBot onRemoved={vi.fn()}/>);
    fireEvent.click(screen.getByRole('button',{name:'Remove'}));
    expect(screen.getByRole('radio',{name:'Remove, keep data'})).toBeChecked();
    expect(screen.getByText(/Core audit, call records, delivered cards, proposals, revisions and Home history/)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Cancel'}));
    expect(axios.post).not.toHaveBeenCalled();
});

it('requires explicit erase selection and keeps the dialog open on failure',async()=>{
    vi.mocked(axios.post).mockRejectedValue(new Error('fixture'));
    render(<RemoveBot onRemoved={vi.fn()}/>);
    fireEvent.click(screen.getByRole('button',{name:'Remove'}));
    fireEvent.click(screen.getByRole('radio',{name:'Remove and erase'}));
    fireEvent.click(screen.getByRole('button',{name:'Remove and erase'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/bot/remove',{erase:true}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Removal is incomplete');
    expect(screen.getByRole('dialog')).toBeVisible();
});

it('submits keep once while busy and reports the completed mode',async()=>{
    let finish!:(value:unknown)=>void;
    vi.mocked(axios.post).mockReturnValue(new Promise(resolve=>{finish=resolve;}));
    const done=vi.fn();render(<RemoveBot onRemoved={done}/>);
    fireEvent.click(screen.getByRole('button',{name:'Remove'}));
    const submit=screen.getByRole('button',{name:'Remove, keep data'});
    fireEvent.click(submit);fireEvent.click(submit);
    expect(axios.post).toHaveBeenCalledTimes(1);
    finish({data:{status:'data_kept'}});
    await waitFor(()=>expect(done).toHaveBeenCalledWith(false));
});
