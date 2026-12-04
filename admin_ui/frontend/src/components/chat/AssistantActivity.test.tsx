// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import AssistantActivity from './AssistantActivity';

vi.mock('axios');
it('renders recorded actions and changes capture only after an explicit selection', async () => {
    vi.mocked(axios.get).mockImplementation(async path => ({
        data: path.endsWith('/settings')
            ? { capture_text: false }
            : {
                  actions: [
                      {
                          id: 3,
                          at: '2026-11-10T00:00:00Z',
                          actor: 'desk',
                          channel: 'telegram',
                          kind: 'approval',
                          result: 'approved',
                          revision: 17,
                          call_id: 'asterisk-call-4',
                          record_id: 'fixture-4',
                          message_text: null,
                      },
                  ],
                  next_before: null,
              },
    }));
    vi.mocked(axios.put).mockResolvedValue({ data: { capture_text: true } });
    render(
        <MemoryRouter>
            <AssistantActivity />
        </MemoryRouter>
    );
    expect(await screen.findByText('desk')).toBeVisible();
    expect(screen.getByText(/Capture includes linked chat messages except agent requests and private call details/)).toBeVisible();
    expect(screen.getByRole('link', { name: 'Revision 17' })).toHaveAttribute(
        'href',
        '/changes?rev=17'
    );
    expect(screen.getByRole('link', { name: 'View call' })).toHaveAttribute(
        'href',
        '/history?id=fixture-4'
    );
    const toggle = screen.getByRole('checkbox', {
        name: 'Capture message text for troubleshooting',
    });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith('/api/chat/activity/settings', {
            capture_text: true,
            expected: false,
        })
    );
});
