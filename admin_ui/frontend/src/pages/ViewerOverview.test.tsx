// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import ViewerOverview from './ViewerOverview';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

describe('Viewer overview header', () => {
    it('uses the shared page header with an entry count and keeps the dashboard link', async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { components: { ai_engine: { state: 'healthy' }, admin_ui: { state: 'healthy' } } } });
        render(<MemoryRouter initialEntries={['/?view=topology']}><ViewerOverview page="Dashboard" /></MemoryRouter>);
        expect(screen.getByRole('heading', { level: 1, name: 'Live System Topology' })).toBeVisible();
        expect(screen.getByRole('link', { name: 'Back to Dashboard' })).toHaveAttribute('href', '/');
        expect(await screen.findByText('ai_engine')).toBeVisible();
        expect(document.querySelector('[data-readiness]')).toHaveTextContent('2 entries');
    });
});
