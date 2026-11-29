// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { describe, expect, it, vi } from 'vitest';
import HelpPage from './HelpPage';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

describe('Help page header', () => {
    it('uses the shared page header and keeps the search field in the left-aligned reading column', async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: [] });
        const { container } = render(<HelpPage />);
        expect(screen.getByRole('heading', { level: 1, name: 'Help' })).toBeVisible();
        expect(screen.getByText('Browse documentation organized by category')).toBeVisible();
        expect(screen.getByRole('textbox', { name: 'Search documentation' })).toBeVisible();
        expect((container.firstElementChild as HTMLElement).className).toMatch(/max-w-6xl/);
        expect((container.firstElementChild as HTMLElement).className).not.toMatch(/mx-auto/);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/docs/categories'));
    });
});
