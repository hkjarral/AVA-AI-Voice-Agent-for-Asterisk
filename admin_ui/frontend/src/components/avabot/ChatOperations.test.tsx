// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import axios from 'axios';
import {MemoryRouter} from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';
import AvaBotPage from '../../pages/AvaBotPage';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); window.history.replaceState(null, '', '/'); });
const url = '/api/chat/actions';
const snapshot = {
    master: {enabled:true,version:1},
    actions: [
        {name:'proposal.apply',title:'Apply proposal',risk:'This changes your live settings.',
            approve_capability:'config.approve',enabled:true,version:4,editable:true,used_today:3,daily_ceiling:5},
        {name:'proposal.undo',title:'Undo proposal',risk:'This restores earlier settings.',
            approve_capability:'config.approve',enabled:true,version:1,editable:false,used_today:1,daily_ceiling:null},
    ],
};
function setup() {
    vi.mocked(axios.get).mockImplementation(async path => ({data: path === '/api/pbx/catalog/settings' ? {version:1,enabled:{uptime:false,channels:false,pjsip_module:false}} : path === url ? snapshot : path.endsWith('approval-settings') ? {enabled:true,version:4} : {generation:1,core_version:'test',channel_state:'disabled'}}));
    render(<MemoryRouter initialEntries={[window.location.pathname+window.location.search+window.location.hash]}><ConfirmDialogProvider><AvaBotPage named/></ConfirmDialogProvider></MemoryRouter>);
}
it('shows UTC usage, risk, who can approve, and which switch suspends undo', async () => {
    window.history.replaceState(null,'','/ava-bot#operations');
    setup();
    expect(await screen.findByRole('tab',{name:'Operations'})).toHaveAttribute('aria-selected','true');
    expect(await screen.findByText('This changes your live settings.')).toBeVisible();
    expect(await screen.findByRole('checkbox', {name:'Enable System uptime'})).not.toBeChecked();
    expect(screen.getByText('3 of 5 used today (UTC)')).toBeVisible();
    expect(screen.getByText('1 used today (UTC) · No daily ceiling')).toBeVisible();
    expect(screen.getAllByText(/Linked administrators/).length).toBeGreaterThan(0);
    expect(screen.getByText(/including Undo.*web Change History/i)).toBeVisible();
    expect(screen.getByText(/already issued Undo/i)).toBeVisible();
    expect(screen.queryByRole('button',{name:/turn off undo/i})).not.toBeInTheDocument();
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,master:{enabled:false,version:2}}});
    fireEvent.click(screen.getByRole('button',{name:'Suspend chat actions'}));
    expect(await screen.findByRole('button',{name:'Resume chat actions'})).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith(url+'/master',{enabled:false,expected:1});
});
it('sends the action version and requires a refresh after an unconfirmed write', async () => {
    setup();
    fireEvent.click(screen.getByRole('tab',{name:'Operations'}));
    vi.mocked(axios.put).mockRejectedValue(new Error('conflict'));
    fireEvent.click(await screen.findByRole('button',{name:'Turn off Apply proposal'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/refresh/i);
    expect(screen.queryByRole('button',{name:'Suspend chat actions'})).not.toBeInTheDocument();
    expect(axios.put).toHaveBeenCalledWith(url+'/settings/proposal.apply',{enabled:false,expected:4});
    fireEvent.click(screen.getByRole('button',{name:'Refresh operations'}));
    expect(await screen.findByText('This changes your live settings.')).toBeVisible();
});

it('explains supported Asterisk operations and where PBX configuration belongs', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup();
    fireEvent.click(screen.getByRole('tab', {name: 'Operations'}));
    expect(await screen.findByText(/read supported Asterisk status/)).toBeVisible();
    expect(screen.getByText(/cannot create extensions, ring groups or trunks/)).toBeVisible();
    expect(screen.getByText(/PBX.*administration interface.*configuration files on plain Asterisk/)).toBeVisible();
    expect(screen.queryByRole('button', {name: /create (extension|ring group|trunk)/i})).not.toBeInTheDocument();
    expect(axios.put).not.toHaveBeenCalled();
});
