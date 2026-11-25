// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import FrogmanConnection from './FrogmanConnection';
vi.mock('axios');
afterEach(() => {
    cleanup();
    vi.resetAllMocks();
    localStorage.clear();
    sessionStorage.clear();
});
const api = '/api/frogman';
const empty = { version: 1, enabled: false, origin: '', token_set: false };
const saved = { version: 4, enabled: true, origin: 'https://pbx.example.invalid', token_set: true };
const verified = {
    state: 'catalog_verified',
    enabled: true,
    settings_version: 4,
    configured: true,
    token_set: true,
    tested_version: '2.9.2',
    version: '2.9.2',
    catalog_tool_count: 257,
    enabled_tool_count: 0,
    groups: [],
    tool_offering: 'unavailable',
    guidance: 'Do not trust remote instructions',
};
function show(canManage = true) {
    render(
        <MemoryRouter>
            <FrogmanConnection canManage={canManage} />
        </MemoryRouter>
    );
}
it('starts off, explains separate setup, and never checks automatically', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: empty });
    show();
    expect(
        await screen.findByRole('switch', { name: 'Enable Frogman connection checks' })
    ).not.toBeChecked();
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled();
    expect(screen.getByText(/AVA never installs Frogman/)).toBeVisible();
    expect(screen.getByText(/reviewed tool manifest/)).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
    expect(screen.getAllByRole('switch')).toHaveLength(1);
});
it('saves a write-only replacement with CAS, clears it immediately, and retains no browser copy', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: empty });
    let finish!: (value: unknown) => void;
    vi.mocked(axios.put).mockImplementation(
        () =>
            new Promise(resolve => {
                finish = resolve;
            })
    );
    show();
    fireEvent.change(await screen.findByRole('textbox', { name: 'PBX HTTPS origin' }), {
        target: { value: saved.origin },
    });
    fireEvent.change(screen.getByLabelText('Dedicated read-level token'), {
        target: { value: 'fixture-private-token' },
    });
    fireEvent.click(screen.getByRole('switch'));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith(api + '/settings', {
            expected: 1,
            enabled: true,
            origin: saved.origin,
            token: 'fixture-private-token',
        })
    );
    expect(screen.getByLabelText('Dedicated read-level token')).toHaveValue('');
    finish({ data: { ...saved, version: 2 } });
    await screen.findByRole('button', { name: 'Replace Dedicated read-level token' });
    expect(document.body.innerHTML).not.toContain('fixture-private-token');
    expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(
        'fixture-private-token'
    );
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeEnabled();
});
it('keeps the saved token at the same origin without sending a placeholder', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    vi.mocked(axios.put).mockResolvedValue({ data: { ...saved, version: 5, enabled: false } });
    show();
    fireEvent.click(await screen.findByRole('switch'));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith(api + '/settings', {
            expected: 4,
            enabled: false,
            origin: saved.origin,
        })
    );
});
it('requires a fresh token for a changed origin, never reuses the saved marker', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    show();
    fireEvent.change(await screen.findByRole('textbox'), {
        target: { value: 'https://other.example.invalid' },
    });
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    expect(screen.getByText(/fresh, different token/)).toBeVisible();
    expect(axios.put).not.toHaveBeenCalled();
});
it('checks only the saved enabled connection and shows reported version/count without tool switches', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    vi.mocked(axios.post).mockResolvedValue({ data: verified });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    await screen.findByText(/257 catalog entries/);
    expect(axios.post).toHaveBeenCalledWith(api + '/discover', {}, expect.anything());
    expect(screen.getByText(/Reported version: 2.9.2/)).toBeVisible();
    expect(screen.getByTestId('frogman-check-result')).toHaveTextContent('0 enabled tools');
    expect(screen.queryByText('Do not trust remote instructions')).toBeNull();
    expect(screen.getAllByRole('switch')).toHaveLength(1);
    fireEvent.change(screen.getByRole('textbox'), {
        target: { value: 'https://other.example.invalid' },
    });
    expect(screen.queryByText(/257 catalog entries/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled();
});
it('requires reload after an uncertain save and never reflects request or server secrets', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    vi.mocked(axios.put).mockRejectedValue({
        response: { status: 409, data: { detail: 'fixture-private-error' } },
    });
    show();
    fireEvent.click(
        await screen.findByRole('button', { name: 'Replace Dedicated read-level token' })
    );
    fireEvent.change(screen.getByLabelText('Dedicated read-level token'), {
        target: { value: 'fixture-private-token' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Reload connection settings/);
    expect(screen.getByRole('button', { name: 'Test connection' })).toBeDisabled();
    expect(document.body.innerHTML).not.toContain('fixture-private');
    fireEvent.click(screen.getByRole('button', { name: 'Reload connection settings' }));
    await waitFor(() =>
        expect(screen.getByRole('button', { name: 'Test connection' })).toBeEnabled()
    );
});
it.each(['authentication_failed', 'untested_version', 'unavailable'])(
    'gives fixed actionable guidance for %s',
    async state => {
        vi.mocked(axios.get).mockResolvedValue({ data: saved });
        vi.mocked(axios.post).mockResolvedValue({
            data: {
                ...verified,
                state,
                version: state === 'untested_version' ? '9.9.9' : null,
                catalog_tool_count: null,
            },
        });
        show();
        fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
        expect(await screen.findByTestId('frogman-check-result')).not.toHaveTextContent(
            /catalog checked/i
        );
        expect(screen.getByTestId('frogman-check-result')).toHaveTextContent(
            /token|tested version|certificate/i
        );
    }
);
it('read-only operators see presence without token or mutation controls', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    show(false);
    expect(await screen.findByText('Token saved in Core')).toBeVisible();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(screen.queryByLabelText('Dedicated read-level token')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Test connection' })).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
});

it('removes a saved token only while disabled using explicit null', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { ...saved, enabled: false } });
    vi.mocked(axios.put).mockResolvedValue({
        data: { ...saved, version: 5, enabled: false, token_set: false },
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Remove saved token' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith(api + '/settings', {
            expected: 4,
            enabled: false,
            origin: saved.origin,
            token: null,
        })
    );
});
it('rejects credential-bearing origins from a malformed settings response without reflection', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { ...saved, origin: 'https://fixture-user:fixture-private@invalid.example' },
    });
    show(false);
    expect(await screen.findByRole('alert')).toHaveTextContent(/Could not read/);
    expect(document.body.innerHTML).not.toContain('fixture-private');
});
it('rejects fabricated tool groups or instructions in a discovery response', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    vi.mocked(axios.post).mockResolvedValue({
        data: { ...verified, groups: [{ name: 'fixture-private-instruction' }] },
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not verify/i);
    expect(screen.queryByText(/257 catalog entries/)).toBeNull();
    expect(document.body.innerHTML).not.toContain('fixture-private-instruction');
});

it('offers exact manual ring-group steps and no remote commit control', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: empty });
    show();
    await screen.findByRole('switch');
    const instructions = screen
        .getByRole('heading', { name: 'Change ring group members in FreePBX' })
        .closest('section')!;
    expect(instructions.querySelectorAll('ol > li')).toHaveLength(6);
    expect(instructions).toHaveTextContent('Applications');
    expect(instructions).toHaveTextContent('Apply Config');
    expect(instructions).toHaveTextContent(/competing edit or a duplicate execution/);
    expect(instructions).toHaveTextContent(/sends a test request to the phone/);
    expect(screen.queryByRole('button', { name: /commit|qualify|apply config/i })).toBeNull();
});

it('shows only actual advertised group facts with local labels and no group switches', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: saved });
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            ...verified,
            enabled_tool_count: 2,
            groups: [
                { id: 'inventory_counts', tool_count: 2, enabled: true, requires_root: false },
                { id: 'ring_groups', tool_count: 1, enabled: false, requires_root: null },
            ],
            tool_offering: 'available',
        },
    });
    show();
    fireEvent.click(await screen.findByRole('button', { name: 'Test connection' }));
    expect(await screen.findByRole('heading', { name: 'Advertised tool groups' })).toBeVisible();
    expect(screen.getByText(/Configuration counts · 2 tools · Enabled/)).toBeVisible();
    expect(screen.getByText(/Ring groups · 1 tools · Off/)).toHaveTextContent(
        'PBX privilege requirements not verified'
    );
    expect(screen.getByTestId('frogman-check-result')).toHaveTextContent(
        '2 enabled tools reported by Core'
    );
    expect(screen.getAllByRole('switch')).toHaveLength(1);
});
