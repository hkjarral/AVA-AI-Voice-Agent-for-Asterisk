// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import axios from 'axios';
import { describe, expect, it, vi } from 'vitest';
import MigrationStatusPage from './MigrationStatusPage';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }));

describe('Migration status header', () => {
    it('uses the shared page header with drift state and import counts and keeps the drift actions', async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: {
            migration: { imported: 3, skipped: ['legacy'] },
            drift: { stored_hash: 'aaaaaaaaaaaaaaaa', current_hash: 'bbbbbbbbbbbbbbbb' },
        } });
        render(<MigrationStatusPage />);
        expect(await screen.findByRole('heading', { level: 1, name: 'Migration status' })).toBeVisible();
        const readiness = document.querySelector('[data-readiness]');
        expect(readiness).toHaveTextContent('YAML drift detected');
        expect(readiness).toHaveTextContent('3 imported');
        expect(readiness).toHaveTextContent('1 skipped');
        expect(screen.getByRole('button', { name: 'Import YAML changes' })).toBeVisible();
        expect(screen.getByRole('button', { name: /Acknowledge/ })).toBeVisible();
    });
});
