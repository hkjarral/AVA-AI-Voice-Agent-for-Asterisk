// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import DockerPage from './DockerPage';
import { clearActivity, getActivity } from '../../components/ui/notify';

vi.mock('axios');
const confirm = vi.hoisted(() => vi.fn());
vi.mock('../../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm }) }));

const container = { id: 'c1', name: 'ai_engine', image: 'fixture/ai-engine', status: 'running', state: 'running', mounts: [] };
let prune: unknown = { job: null };
beforeEach(() => {
    vi.resetAllMocks();
    clearActivity();
    confirm.mockResolvedValue(true);
    prune = { job: null };
    vi.mocked(axios.get).mockImplementation(async url => ({ data:
        url === '/api/system/containers' ? [container] : url === '/api/system/docker/prune' ? prune : url === '/api/system/docker/disk-usage' ? null : {} }));
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('reports a restart failure as a persistent toast and a recent-activity entry, not inline', async () => {
    vi.mocked(axios.post).mockRejectedValueOnce({ message: 'fixture refused', response: { data: { detail: 'Engine is busy' } } });
    render(<MemoryRouter><DockerPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Restart container ai_engine' }));
    const message = await screen.findByText(/^Failed to restart/);
    expect(message.closest('[role="alert"]')).toHaveAttribute('aria-live', 'assertive');
    expect(getActivity().entries[0]).toMatchObject({ kind: 'error' });
    expect(getActivity().entries[0].message).toMatch(/^Failed to restart/);
});

it('records a successful restart as a long-running result', async () => {
    vi.mocked(axios.post).mockResolvedValueOnce({ data: {} });
    render(<MemoryRouter><DockerPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Restart container ai_engine' }));
    await waitFor(() => expect(getActivity().entries[0]).toMatchObject({ kind: 'success', message: 'Container "ai_engine" restarted successfully' }));
    expect(await screen.findByText('Container "ai_engine" restarted successfully')).toBeVisible();
});

it('reports a cleanup that was not queued through notify', async () => {
    vi.mocked(axios.post).mockResolvedValueOnce({ data: { job: { job_id: 'j2', status: 'running', elapsed_seconds: 0, timeout_seconds: 600, error: null,
        steps: [{ resource: 'build_cache', status: 'running', reclaimed: null, error: null }] } } });
    render(<MemoryRouter><DockerPage /></MemoryRouter>);
    const images = await screen.findByRole('button', { name: 'Clean unused images' });
    await waitFor(() => expect(images).toBeEnabled());
    fireEvent.click(images);
    await waitFor(() => expect(getActivity().entries[0]?.message).toBe('Unused images cleanup was not queued. Another cleanup is running. Retry when it finishes.'));
});
