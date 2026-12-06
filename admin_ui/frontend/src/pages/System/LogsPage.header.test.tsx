// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import axios from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import LogsPage from './LogsPage';

vi.mock('axios');

function Location() {
    const location = useLocation();
    return <output data-testid="location">{location.search}</output>;
}

function renderLogs(query = '?mode=raw') {
    return render(<MemoryRouter initialEntries={['/logs' + query]}><LogsPage /><Location /></MemoryRouter>);
}

describe('LogsPage header', () => {
    beforeEach(() => {
        vi.mocked(axios.get).mockReset();
        vi.mocked(axios.get).mockImplementation(async (url: string) => {
            if (url === '/api/calls/filters') return { data: { providers: [], pipelines: [], contexts: [], outcomes: [] } };
            if (url === '/api/calls') return { data: { calls: [], total: 0, page: 1, page_size: 20, total_pages: 1 } };
            return { data: { logs: '2026 INFO ready\n2026 ERROR failed\n' } };
        });
        Element.prototype.scrollIntoView = vi.fn();
    });
    afterEach(cleanup);

    it('uses the shared page header with a readiness line and no full-width controls', async () => {
        const { container } = renderLogs();
        await act(async () => Promise.resolve());
        expect(screen.getByRole('heading', { level: 1, name: 'Logs' })).toBeInTheDocument();
        const readiness = container.querySelector('[data-readiness]') as HTMLElement;
        expect(readiness).toHaveTextContent('AI Engine·Raw·Live·2 lines');
        const titleRow = container.querySelector('[data-page-title-row]') as HTMLElement;
        expect(within(titleRow).getByRole('button', { name: /Export/ })).toBeInTheDocument();
        expect(within(titleRow).getByRole('button', { name: 'Live' })).toBeInTheDocument();
        expect(within(titleRow).getByTitle('Refresh Now')).toBeInTheDocument();
        expect(within(titleRow).queryByRole('combobox')).not.toBeInTheDocument();
        expect(titleRow.querySelector('.w-full')).toBeNull();
    });

    it('switches the view through tabs bound to the mode parameter', async () => {
        const { container } = renderLogs();
        await act(async () => Promise.resolve());
        const tabs = screen.getByRole('tablist', { name: 'Log view' });
        expect(within(tabs).getByRole('tab', { name: 'Raw' })).toHaveAttribute('aria-selected', 'true');
        await act(async () => { fireEvent.click(within(tabs).getByRole('tab', { name: 'Troubleshoot' })); });
        expect(within(tabs).getByRole('tab', { name: 'Troubleshoot' })).toHaveAttribute('aria-selected', 'true');
        expect(screen.getByTestId('location').textContent).toContain('mode=troubleshoot');
        expect(screen.getByTestId('location').textContent).not.toContain('tab=');
        expect(container.querySelector('[data-readiness]')).toHaveTextContent('AI Engine·Troubleshoot·Live·0 events');
    });

    it('selects the legacy events mode as Troubleshoot', async () => {
        renderLogs('?mode=events');
        await act(async () => Promise.resolve());
        expect(screen.getByRole('tab', { name: 'Troubleshoot' })).toHaveAttribute('aria-selected', 'true');
    });

    it('chooses the container with chips and keeps the container parameter', async () => {
        const { container } = renderLogs();
        await act(async () => Promise.resolve());
        const chips = screen.getByRole('radiogroup', { name: 'Container' });
        expect(within(chips).getByRole('radio', { name: 'AI Engine' })).toHaveAttribute('aria-checked', 'true');
        await act(async () => { fireEvent.click(within(chips).getByRole('radio', { name: 'Local AI Server' })); });
        expect(within(chips).getByRole('radio', { name: 'Local AI Server' })).toHaveAttribute('aria-checked', 'true');
        expect(screen.getByTestId('location').textContent).toContain('container=local_ai_server');
        expect(axios.get).toHaveBeenCalledWith('/api/logs/local_ai_server', expect.anything());
        expect(container.querySelector('[data-readiness]')).toHaveTextContent('Local AI Server');
    });

    it('pauses and resumes polling from the header', async () => {
        const { container } = renderLogs();
        await act(async () => Promise.resolve());
        fireEvent.click(screen.getByRole('button', { name: 'Live' }));
        expect(screen.getByRole('button', { name: 'Paused' })).toBeInTheDocument();
        expect(container.querySelector('[data-readiness]')).toHaveTextContent('Paused');
    });

    it('keeps the raw filters in a shared filter bar and the log pane in a bordered mono card', async () => {
        renderLogs();
        await act(async () => Promise.resolve());
        const bar = screen.getByRole('group', { name: 'Raw log filters' });
        expect(bar.className).toContain('rounded-xl');
        expect(bar.className).toContain('bg-card');
        for (const level of ['error', 'warning', 'info', 'debug']) expect(within(bar).getByLabelText(level)).toBeInTheDocument();
        expect(within(bar).getByPlaceholderText('text match…')).toBeInTheDocument();
        expect(within(bar).getByLabelText('Scroll to Bottom')).toBeInTheDocument();
        const pane = screen.getByRole('region', { name: 'Log output' });
        expect(pane.className).toContain('font-mono');
        expect(pane.className).toContain('text-xs');
        expect(pane.className).toContain('border');
    });
});
