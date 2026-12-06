// @vitest-environment jsdom

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Link, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { SetupGuard } from './App';

vi.mock('axios');
vi.mock('./components/layout/AppShell', () => ({ default: ({ children }: { children: React.ReactNode }) => <main aria-label="Application">{children}</main> }));

const guardedRoutes = (
  <MemoryRouter initialEntries={['/one']}>
    <SetupGuard>
      <Routes>
        <Route path="/one" element={<><span>Page one</span><Link to="/two">Next</Link></>} />
        <Route path="/two" element={<span>Page two</span>} />
      </Routes>
    </SetupGuard>
  </MemoryRouter>
);

describe('SetupGuard', () => {
  beforeEach(() => {
    vi.mocked(axios.get).mockReset();
    vi.mocked(axios.isAxiosError).mockReset();
  });

  it.each([{ configured: false }, { configured: true, resume_required: true }])('routes fresh/incomplete setup to the wizard and permits an explicit return to Dashboard', async (status) => {
    vi.mocked(axios.get).mockResolvedValue({ data: status });
    render(<MemoryRouter initialEntries={['/']}><SetupGuard><Routes>
      <Route path="/" element={<span>Dashboard content</span>} />
      <Route path="/wizard" element={<><span>First call setup</span><Link to="/">Continue to Dashboard</Link></>} />
    </Routes></SetupGuard></MemoryRouter>);
    expect(await screen.findByText('First call setup')).toBeTruthy();
    expect(screen.queryByText('Dashboard content')).toBeNull();
    fireEvent.click(screen.getByText('Continue to Dashboard'));
    expect(await screen.findByText('Dashboard content')).toBeTruthy();
    expect(axios.get).toHaveBeenCalledTimes(1);
  });

  it('shows the shell during setup detection and defers the page until configured', async () => {
    let ready!: (value: { data: { configured: boolean } }) => void;
    vi.mocked(axios.get).mockReturnValue(new Promise(resolve => { ready = resolve; }));
    render(guardedRoutes);
    const shell = screen.getByRole('main', {name: 'Application'});
    expect(screen.queryByText('Page one')).toBeNull();
    ready({data: {configured: true}});
    await screen.findByText('Page one');
    expect(screen.getByRole('main', {name: 'Application'})).toBe(shell);
  });

  it('does not repeat setup detection on ordinary route changes', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { configured: true } });
    render(guardedRoutes);

    await screen.findByText('Page one');
    fireEvent.click(screen.getByText('Next'));
    await screen.findByText('Page two');

    expect(axios.get).toHaveBeenCalledTimes(1);
  });

  it('recovers automatically from one transient setup probe failure', async () => {
    vi.mocked(axios.get)
      .mockRejectedValueOnce({ code: 'ERR_CANCELED' })
      .mockResolvedValueOnce({ data: { configured: true } });

    render(guardedRoutes);

    await waitFor(() => expect(axios.get).toHaveBeenCalledTimes(2), { timeout: 2000 });
    expect(await screen.findByText('Page one')).toBeTruthy();
    expect(screen.queryByText('Backend unavailable')).toBeNull();
  });

  it('distinguishes an HTTP setup failure from an unreachable backend', async () => {
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.get).mockRejectedValue({ response: { status: 503 } });

    render(guardedRoutes);

    expect(await screen.findByText('Setup status check failed', {}, { timeout: 2000 })).toBeTruthy();
    expect(screen.getByText(/backend API returned HTTP 503/)).toBeTruthy();
    expect(screen.queryByText('Backend unavailable')).toBeNull();
    expect(screen.queryByText(/running and reachable/)).toBeNull();
  });
});

it('opens the first-call wizard from a bookmarked settings page on a fresh install', async () => {
  vi.mocked(axios.get).mockResolvedValue({ data: { configured: false } });
  render(<MemoryRouter initialEntries={['/pipelines']}><SetupGuard><Routes>
    <Route path="/pipelines" element={<span>Pipeline settings</span>} />
    <Route path="/wizard" element={<span>First call setup</span>} />
  </Routes></SetupGuard></MemoryRouter>);
  expect(await screen.findByText('First call setup')).toBeTruthy();
  expect(screen.queryByText('Pipeline settings')).toBeNull();
});
