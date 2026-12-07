// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { ChipGroup, PeriodChips, useStoredPeriod } from './PeriodChips';
import { OutcomeBadge, StatusBadge } from './StatusBadge';
import { ShareBar } from './ShareBar';
import { CardFootnote, CardHeader, Figure, SummaryCard } from './SummaryCard';
import { PageHeader } from './PageHeader';
import { DataTable } from './DataTable';

vi.mock('axios');
const auth = vi.hoisted(() => ({ user: { username: 'synthetic-operator' }, token: 'synthetic-session' }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => auth }));
beforeEach(() => {
    vi.resetAllMocks();
    auth.token += 'x';
    vi.mocked(axios.get).mockResolvedValue({ data: {} });
    vi.mocked(axios.put).mockImplementation(async (_url, body) => ({ data: body }));
});

it('offers exactly 24h · 7d · 30d · All as an accessible radio group without a help glyph', () => {
    const change = vi.fn();
    render(<PeriodChips label="Outcomes period" value="7d" onChange={change} />);
    const group = screen.getByRole('radiogroup', { name: 'Outcomes period' });
    expect(screen.getAllByRole('radio').map(radio => radio.textContent)).toEqual(['24h', '7d', '30d', 'All']);
    expect(screen.getByRole('radio', { name: '7d' })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('radio', { name: '7d' })).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('radio', { name: '24h' })).toHaveAttribute('tabindex', '-1');
    expect(group.parentElement?.querySelector('button[aria-expanded]')).toBeNull();
    expect(change).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('radio', { name: 'All' }));
    expect(change).toHaveBeenCalledWith('all');
    // Arrows move focus only; the choice (and its save) is committed by Enter, Space or a click.
    change.mockClear();
    fireEvent.keyDown(screen.getByRole('radio', { name: '7d' }), { key: 'ArrowRight' });
    expect(change).not.toHaveBeenCalled();
    expect(screen.getByRole('radio', { name: '30d' })).toHaveFocus();
    expect(screen.getByRole('radio', { name: '30d' })).toHaveAttribute('tabindex', '0');
    fireEvent.click(screen.getByRole('radio', { name: '30d' }));
    expect(change).toHaveBeenCalledWith('30d');
});

it('lets a card supply its own chip set and allows no chip to be checked', () => {
    render(<ChipGroup label="Calls window" value={undefined} options={[{ value: '30m', label: '30m' }, { value: '1h', label: '1h' }]} onChange={() => {}} />);
    expect(screen.getAllByRole('radio').every(radio => radio.getAttribute('aria-checked') === 'false')).toBe(true);
    expect(screen.getByRole('radio', { name: '30m' })).toHaveAttribute('tabindex', '0');
});

it('draws an optional adornment before a chip label without changing its accessible name', () => {
    render(<ChipGroup label="Channel" value="a" options={[{ value: 'a', label: 'Alpha', adornment: <i aria-hidden="true" data-testid="dot" /> }, { value: 'b', label: 'Beta' }]} onChange={() => {}} />);
    const chip = screen.getByRole('radio', { name: 'Alpha' });
    expect(chip).toContainElement(screen.getByTestId('dot'));
    expect(chip.firstElementChild).toBe(screen.getByTestId('dot'));
    expect(screen.getByRole('radio', { name: 'Beta' }).querySelector('i')).toBeNull();
});

it('remembers a chosen period per account under its storage key and reads it back', async () => {
    function Card() {
        const stored = useStoredPeriod('agents.calls');
        return <><output>{stored.period ?? 'none'}</output><PeriodChips label="Agent calls period" value={stored.period ?? '24h'} onChange={() => {}} storageKey="agents.calls" /></>;
    }
    vi.mocked(axios.get).mockResolvedValue({ data: { periods: { 'providers.latency': '30d' } } });
    render(<Card />);
    await waitFor(() => expect(axios.get).toHaveBeenCalled());
    await act(async () => fireEvent.click(screen.getByRole('radio', { name: '7d' })));
    await waitFor(() => expect(screen.getByText('7d', { selector: 'output' })).toBeVisible());
    // The whole group is sent so the server's shallow merge keeps the other page's choice.
    expect(vi.mocked(axios.put).mock.calls[0][1]).toEqual({ periods: { 'providers.latency': '30d', 'agents.calls': '7d' } });
});

it('tints outcome badges and renders them as filters when given a link or handler', () => {
    const filter = vi.fn();
    render(<MemoryRouter>
        <OutcomeBadge outcome="completed" />
        <OutcomeBadge outcome="transferred" />
        <OutcomeBadge outcome="failed" count={2} to="/history?outcome=failed" />
        <OutcomeBadge outcome="abandoned" count={1} onClick={filter} />
        <OutcomeBadge outcome="no_response" />
        <OutcomeBadge outcome="something_else" />
        <StatusBadge tone="neutral">Not linked</StatusBadge>
    </MemoryRouter>);
    expect(screen.getByText('Completed')).toHaveClass('bg-success-muted', 'text-success');
    expect(screen.getByText('Transferred')).toHaveClass('bg-info-muted', 'text-info');
    expect(screen.getByRole('link', { name: '2 Failed' })).toHaveClass('bg-danger-muted', 'text-danger');
    expect(screen.getByRole('link', { name: '2 Failed' })).toHaveAttribute('href', '/history?outcome=failed');
    fireEvent.click(screen.getByRole('button', { name: '1 Abandoned' }));
    expect(filter).toHaveBeenCalledOnce();
    expect(screen.getByRole('button', { name: '1 Abandoned' })).toHaveClass('bg-brand-muted', 'text-brand-text');
    expect(screen.getByText('No response')).toHaveClass('text-muted-foreground');
    expect(screen.getByText('Unknown')).toHaveClass('text-muted-foreground');
    expect(screen.getByText('Not linked')).toHaveClass('text-muted-foreground');
});

it('draws share bars in the accent token over the muted track with a label/value row', () => {
    const { container } = render(<><ShareBar label="Desk" valueLabel="61%" value={61} /><ShareBar value={3} max={4} ariaLabel="3 of 4 ready" /></>);
    expect(screen.getByText('Desk')).toBeVisible();
    expect(screen.getByText('61%')).toHaveClass('tabular-nums');
    const fills = container.querySelectorAll('[data-share-fill]');
    expect(fills[0]).toHaveClass('bg-brand-text');
    expect(fills[0]).toHaveStyle({ width: '61%' });
    expect(fills[1]).toHaveStyle({ width: '75%' });
    expect(fills[0].parentElement).toHaveClass('bg-muted');
    expect(screen.getByRole('img', { name: '3 of 4 ready' })).toBeVisible();
});

it('renders card header meta, figures and one footnote line without glyph slots', () => {
    const { container } = render(<SummaryCard title="Agents" meta="4 configured" footnote="Issue counts are not added to the total.">
        <Figure value={3} caption="Enabled" />
    </SummaryCard>);
    expect(screen.getByRole('region', { name: 'Agents' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Agents' })).toHaveClass('font-medium');
    expect(screen.getByText('4 configured')).toHaveClass('text-muted-foreground');
    expect(screen.getByText('3')).toHaveClass('tabular-nums', 'font-semibold');
    expect(screen.getByText('Issue counts are not added to the total.')).toHaveClass('text-xs', 'text-muted-foreground');
    expect(container.querySelector('button[aria-expanded]')).toBeNull();
    expect(container.querySelector('.font-bold, .text-\\[10px\\], .uppercase')).toBeNull();
    render(<><CardHeader title="Calls" /><CardFootnote>Call starts</CardFootnote></>);
    expect(screen.getByRole('heading', { name: 'Calls' })).toBeVisible();
});

it('keeps page header actions on the title row and one readiness line without a help glyph', () => {
    const { container } = render(<PageHeader eyebrow="Voice workspace" title="Dashboard"
        readiness={{ label: 'Ready to take calls', facts: ['Sample checked 12s ago'], ready: true, action: <a href="/asterisk">View checks ↗</a> }}
        actions={<button type="button">Refresh</button>} />);
    const title = screen.getByRole('heading', { name: 'Dashboard' });
    expect(title.closest('[data-page-title-row]')).toContainElement(screen.getByRole('button', { name: 'Refresh' }));
    expect(screen.getByText('Sample checked 12s ago').closest('[data-readiness]')).toContainElement(screen.getByRole('link', { name: 'View checks ↗' }));
    expect(screen.getByText('Voice workspace')).not.toHaveClass('uppercase');
    expect(container.querySelector('button[aria-expanded]')).toBeNull();
});

it('renders table column headers as plain text in the mock header style', () => {
    render(<DataTable columns={[{ key: 'agent', header: 'Agent' }]} rows={[{ agent: 'Desk' }]} empty="None" />);
    expect(screen.getByRole('columnheader', { name: 'Agent' })).toHaveClass('uppercase', 'font-medium');
    expect(screen.getByRole('columnheader').querySelector('button')).toBeNull();
});
