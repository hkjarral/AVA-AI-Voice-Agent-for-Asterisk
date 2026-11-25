// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import MyChatPanel from './MyChatPanel';
vi.mock('axios');
afterEach(() => vi.resetAllMocks());

describe('My chat', () => {
    it('shows the single-use code only for its channel and clears it when switching channels', async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: [] });
        vi.mocked(axios.post).mockResolvedValue({
            data: { code: 'synthetic-once', expires_at: Date.now() / 1000 + 600 },
        });
        render(<MyChatPanel named />);
        await screen.findByText('You have no linked chats.');
        fireEvent.click(screen.getByRole('button', { name: 'Create linking code' }));
        expect(await screen.findByText('synthetic-once')).toBeVisible();
        expect(axios.post).toHaveBeenCalledWith(
            '/api/chat/me/codes',
            { channel: 'telegram' },
            expect.anything()
        );
        fireEvent.change(screen.getByLabelText('Chat app'), { target: { value: 'slack' } });
        expect(screen.queryByText('synthetic-once')).toBeNull();
    });
    it('only removes a selected own link after confirmation and refreshes from Core', async () => {
        vi.mocked(axios.get)
            .mockResolvedValueOnce({
                data: [{ id: 'own', channel: 'telegram', external_id: 'fixture-sender' }],
            })
            .mockResolvedValue({ data: [] });
        vi.mocked(axios.delete).mockResolvedValue({});
        render(<MyChatPanel named />);
        fireEvent.click(await screen.findByRole('button', { name: 'Unlink fixture-sender' }));
        expect(axios.delete).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Confirm unlink' }));
        expect(await screen.findByText('You have no linked chats.')).toBeVisible();
        await waitFor(() =>
            expect(axios.delete).toHaveBeenCalledWith('/api/chat/me/links/own', expect.anything())
        );
    });
    it('explains the named-account requirement without loading or issuing codes for recovery', () => {
        render(<MyChatPanel named={false} />);
        expect(
            screen.getByText('Sign in with a named operator account to link a chat.')
        ).toBeVisible();
        expect(axios.get).not.toHaveBeenCalled();
        expect(screen.queryByRole('button', { name: 'Create linking code' })).toBeNull();
    });
});
it('shows the shared numbered direct-link check next to the named account controls',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    render(<MyChatPanel named/>);
    const steps=(await screen.findByText('Link your own chat account',{selector:'summary'})).closest('details')!;
    expect(steps.querySelectorAll('ol > li')).toHaveLength(7);
    expect(steps).toHaveTextContent('Your AVA account is linked.');
});

it.each([
    [403, /Telegram.*verified.*AVA Bot.*Overview.*ready.*Create linking code/i],
    [429, /ten minutes/i],
    [503, /storage.*administrator/i],
    [401, /sign in again/i],
    [0, /connection.*Create linking code/i],
])('gives a next step when issuing a code returns %i',async(status,expected)=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.post).mockRejectedValue({response:{status,data:{detail:'private-error-canary'}}});
    render(<MyChatPanel named/>);
    await screen.findByText('You have no linked chats.');
    fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(expected);
    expect(screen.getByRole('alert')).not.toHaveTextContent('private-error-canary');
});
