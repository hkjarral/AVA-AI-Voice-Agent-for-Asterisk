// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import savedPayload from '../__payloads__/LogsPage.json';
import LogsPage from './LogsPage';

vi.mock('axios');

describe('LogsPage empty results', () => {
    beforeEach(() => {
        vi.mocked(axios.get).mockReset();
        Element.prototype.scrollIntoView = vi.fn();
    });
    afterEach(() => {
        vi.restoreAllMocks();
    });

    const renderLogs = (query: string, logs: string) => {
        vi.mocked(axios.get).mockResolvedValue({ data: { logs } });
        return render(<MemoryRouter initialEntries={['/logs?mode=raw' + query]}><LogsPage /></MemoryRouter>);
    };

    it('sends the selected diagnostics options and time window to the support endpoint', async () => {
        vi.mocked(axios.post).mockReturnValue(new Promise(() => {}));
        renderLogs('', 'ready');
        fireEvent.click(screen.getByRole('button', {name:'Export'}));
        fireEvent.click(screen.getByRole('button', {name:/System diagnostics/}));
        fireEvent.change(screen.getByLabelText('Time window'), {target:{value:'6'}});
        fireEvent.click(screen.getByLabelText('Sanitized current configuration'));
        fireEvent.click(screen.getByRole('button', {name:'Download diagnostics'}));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith(savedPayload.endpoint, savedPayload.body, {responseType:'blob'}));
    });

    it('uses the shared empty state when the raw log output is empty', async () => {
        renderLogs('', '');
        expect(await screen.findByRole('heading', { name: 'No logs available...' })).toBeInTheDocument();
    });

    it('retains the search-specific message when existing lines do not match', async () => {
        renderLogs('&q=missing', 'INFO ready');
        expect(await screen.findByRole('heading', { name: 'No lines match the filter.' })).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: 'No logs available...' })).not.toBeInTheDocument();
    });

    it('preserves debug setup instructions and the selected container name', async () => {
        renderLogs('&raw_levels=debug&q=missing&container=local_ai_server', 'INFO ready');
        expect(await screen.findByRole('heading', { name: 'No debug logs found.' })).toBeInTheDocument();
        expect(screen.getByText('LOG_LEVEL=DEBUG')).toBeInTheDocument();
        expect(screen.getByText('docker compose up -d --force-recreate local_ai_server')).toBeInTheDocument();
    });

    it('retains guidance for a level-specific deep link with no matching lines', async () => {
        renderLogs('&raw_levels=trace&q=missing', 'INFO ready');
        expect(await screen.findByRole('heading', { name: 'No logs found for selected level(s): trace' })).toBeInTheDocument();
        expect(screen.getByText("Try selecting additional levels like 'info' or 'warning'.")).toBeInTheDocument();
    });
});
