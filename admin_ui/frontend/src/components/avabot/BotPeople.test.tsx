// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import BotPeople from './BotPeople';

vi.mock('axios');
afterEach(() => vi.resetAllMocks());
const operator = {
    id: 'person',
    username: 'desk',
    disabled: false,
    role: 'viewer',
    capabilities: ['calls.read'],
};
const link = {
    id: 'link',
    account_id: 'person',
    channel: 'telegram',
    external_id: 'fixture-sender',
    last_used_at: null,
};

function serve() {
    let links = [link];
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url === '/api/users' ? { users: [operator] } : links,
    }));
    vi.mocked(axios.delete).mockImplementation(async () => {
        links = [];
        return { data: null };
    });
}

it('shows the linked account and effective actions and confirms revocation', async () => {
    serve();
    render(<BotPeople named={false} />);
    expect(await screen.findByText('desk')).toBeVisible();
    expect(screen.getByText('Read call counts')).toBeVisible();
    expect(screen.queryByText('Place calls from chat')).toBeNull();
    expect(screen.getByRole('link', { name: 'Edit permissions in Users' })).toHaveAttribute(
        'href',
        '/users'
    );
    fireEvent.click(screen.getByRole('button', { name: 'Unlink fixture-sender' }));
    expect(axios.delete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm unlink' }));
    expect(await screen.findByText('No linked accounts.')).toBeVisible();
    await waitFor(() =>
        expect(axios.delete).toHaveBeenCalledWith('/api/chat/links/link', expect.anything())
    );
});

it('preserves the distinction between an empty directory and an unavailable one', async () => {
    vi.mocked(axios.get).mockRejectedValue(new Error('private diagnostics'));
    render(<BotPeople named={false} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load linked accounts');
    expect(screen.queryByText('No linked accounts.')).toBeNull();
    expect(screen.queryByText(/private diagnostics/)).toBeNull();
});

it('shows the reply language in effect for a link when the server reports it, and nothing when it does not', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url === '/api/users' ? { users: [operator] } : [link, {...link, id: 'second', external_id: 'fixture-two', effective_language: 'pt-BR'}],
    }));
    render(<BotPeople named={false} />);
    expect(await screen.findByText('telegram · fixture-two · replies in Português')).toBeVisible();
    expect(screen.getByText('telegram · fixture-sender')).toBeVisible();
});

it('shows what each linked chat can propose when the server reports it', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url === '/api/users' ? { users: [operator] } : [
            {...link, chat_actions: ['Restart an AVA service', 'Apply a proposed change']},
            {...link, id: 'second', external_id: 'fixture-two', chat_actions: []},
            {...link, id: 'third', external_id: 'fixture-three'},
        ],
    }));
    render(<BotPeople named={false} />);
    expect(await screen.findByText('Chat actions: Restart an AVA service · Apply a proposed change')).toBeVisible();
    expect(screen.getByText('Chat actions: none this person can propose now (check Tools > AVA Bot > Actions)')).toBeVisible();
    expect(screen.getAllByText(/^Chat actions:/)).toHaveLength(2);
});
