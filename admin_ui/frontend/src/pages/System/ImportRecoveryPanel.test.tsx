// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, render, screen} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {MemoryRouter} from 'react-router-dom';
import {afterEach, expect, it, vi} from 'vitest';
import axios from 'axios';
import ChangeHistoryPage from './ChangeHistoryPage';

vi.mock('axios', () => ({default: {get: vi.fn(), post: vi.fn()}}));
afterEach(() => {cleanup(); vi.resetAllMocks();});
const open = () => render(<MemoryRouter><ChangeHistoryPage /></MemoryRouter>);
const page = {data: {revisions: [], next_before: null}};
const incident = {group_id: 'a'.repeat(32), files: {yaml: 'missing', env: 'original contents'}};

it('shows current file states only for an unresolved incident and requires confirmation', async () => {
    vi.mocked(axios.get).mockResolvedValueOnce({data: {...page.data, import_recovery: [incident]}}).mockResolvedValue(page);
    vi.mocked(axios.post).mockResolvedValue({data: {rev: 42}});
    open();
    expect(await screen.findByText('missing')).toBeVisible();
    expect(screen.getByText('original contents')).toBeVisible();
    await userEvent.click(screen.getByRole('button', {name: 'Accept the current files as they are'}));
    expect(axios.post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', {name: 'Cancel'}));
    await userEvent.click(screen.getByRole('button', {name: 'Accept the current files as they are'}));
    await userEvent.click(screen.getByRole('button', {name: 'Confirm acceptance'}));
    expect(axios.post).toHaveBeenCalledWith('/api/changes/import-recovery/' + incident.group_id + '/accept',
        {decision: 'accept_current_files'});
    expect(await screen.findByText(/Accepted.*revision 42/i)).toBeVisible();
    expect(screen.queryByRole('button', {name: 'Accept the current files as they are'})).not.toBeInTheDocument();
});

it('hides the action during normal operation', async () => {
    vi.mocked(axios.get).mockResolvedValue(page);
    open();
    await screen.findByRole('heading', {name: 'No revisions yet'});
    expect(screen.queryByRole('button', {name: /accept/i})).not.toBeInTheDocument();
});
