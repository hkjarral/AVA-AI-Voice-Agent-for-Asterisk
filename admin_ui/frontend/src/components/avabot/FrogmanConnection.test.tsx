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
    expect(screen.getByText('Optional. Your PBX administrator installs Frogman 2.9.2; AVA connects with a dedicated read-level token.')).toBeVisible();
    // The setup detail sits in a collapsed disclosure instead of above the form.
    expect(screen.getByText(/AVA never installs Frogman/)).not.toBeVisible();
    fireEvent.click(screen.getByText('How to get the address and token', { selector: 'summary' }));
    expect(screen.getByText(/AVA never installs Frogman/)).toBeVisible();
    expect(screen.getByText(/Other Frogman tools stay unavailable/)).toBeVisible();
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
    fireEvent.change(await screen.findByRole('textbox', {name: 'PBX HTTPS origin'}), {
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
    expect(screen.getByTestId('frogman-check-result')).toHaveTextContent('0 available read tools');
    expect(screen.queryByText('Do not trust remote instructions')).toBeNull();
    expect(screen.getAllByRole('switch')).toHaveLength(1);
    fireEvent.change(screen.getByRole('textbox', {name: 'PBX HTTPS origin'}), {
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
            /token|tested.*version|certificate|HTTPS/i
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

it('keeps the supplied group panel but does not mount the retired membership preview', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: empty});
    render(<MemoryRouter><FrogmanConnection canManage groupPanel={<p>Saved group panel</p>}/></MemoryRouter>);
    await screen.findByRole('switch');
    expect(screen.getByText('Saved group panel')).toBeVisible();
    expect(screen.queryByRole('button', {name: /membership preview|commit|qualify|apply config/i})).toBeNull();
    expect(axios.get).toHaveBeenCalledTimes(1);
    expect(axios.post).not.toHaveBeenCalled();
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
    expect(await screen.findByRole('heading', { name: 'Saved read groups' })).toBeVisible();
    expect(screen.getByText(/Configuration counts · 2 tools · Selected/)).toBeVisible();
    expect(screen.getByText(/Ring groups · 1 tools · Off/)).toHaveTextContent(
        'PBX access has not been checked'
    );
    expect(screen.getByTestId('frogman-check-result')).toHaveTextContent(
        '2 available read tools'
    );
    expect(screen.getAllByRole('switch')).toHaveLength(1);
});

const pem = '-----BEGIN CERTIFICATE-----\nU1lOVEhFVElDLUNFUlRJRklDQVRF\n-----END CERTIFICATE-----';
it('offers private CA input only to an administrator and saves no browser copy', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: false}});
    vi.mocked(axios.put).mockResolvedValue({data: {...saved, version: 5, trusted_ca_set: true}});
    show();
    fireEvent.change(await screen.findByRole('textbox', {name: 'Trusted CA certificate (PEM)'}), {target: {value: pem}});
    expect(screen.getByRole('button', {name: 'Test connection'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith(api+'/settings', {
        expected: 4, enabled: true, origin: saved.origin, trusted_ca_pem: pem,
    }));
    expect(screen.getByRole('textbox', {name: 'Trusted CA certificate (PEM)'})).toHaveValue('');
    expect(document.body.innerHTML).not.toContain('U1lOVEhFVElDLUNFUlRJRklDQVRF');
    expect(JSON.stringify({...localStorage,...sessionStorage})).not.toContain(pem);
    expect(await screen.findByText('Private CA certificate saved')).toBeVisible();
});
it('keeps the saved CA by omission and clears it only with explicit null', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: true}});
    vi.mocked(axios.put).mockResolvedValue({data: {...saved, version: 5, trusted_ca_set: false}});
    show();
    fireEvent.click(await screen.findByRole('button', {name: 'Use system trusted certificates'}));
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith(api+'/settings', {
        expected: 4, enabled: true, origin: saved.origin, trusted_ca_pem: null,
    }));
});
it('withholds PEM input from readers and never reflects an unexpected returned certificate', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: true, trusted_ca_pem: 'PRIVATE_SERVER_CERTIFICATE'}});
    show(false);
    await screen.findByText('Private CA certificate saved');
    expect(screen.queryByRole('textbox', {name: 'Trusted CA certificate (PEM)'})).toBeNull();
    expect(document.body.innerHTML).not.toContain('PRIVATE_SERVER_CERTIFICATE');
});
it('keeps older Core connection settings usable without inventing CA support', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: saved});
    show();
    await screen.findByRole('button', {name: 'Test connection'});
    expect(screen.queryByRole('textbox', {name: 'Trusted CA certificate (PEM)'})).toBeNull();
    expect(screen.getByText(/Update Core to save a private CA certificate/)).toBeVisible();
});
it('shows the agreed title and separate upstream licence without the retired preview', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: empty});
    show();
    expect(await screen.findByRole('heading', {name: 'Unlock full FreePBX control (optional)'})).toBeVisible();
    expect(screen.getByText(/Frogman is a separate project licensed under AGPL-3.0/)).toBeVisible();
    expect(screen.queryByRole('button', {name: /Get membership preview/})).toBeNull();
});
it.each([
    ['certificate_untrusted','The PBX certificate is not trusted.'],
    ['unavailable','AVA could not reach Frogman.'],
    ['invalid_catalog','Frogman returned an unexpected tool list.'],
    ['response_too_large','Frogman returned too much data.'],
    ['authentication_failed',"Frogman rejected AVA's access token."],
    ['untested_version','FreePBX access is paused: installed Frogman 2.8.0 has not been tested with AVA.'],
])('gives distinct numbered recovery for %s without reflecting remote instructions', async (state, message) => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: false}});
    vi.mocked(axios.post).mockResolvedValue({data: {...verified, state, version: state==='untested_version'?'2.8.0':'2.9.2', guidance: 'PRIVATE_REMOTE_INSTRUCTION'}});
    show();
    fireEvent.click(await screen.findByRole('button', {name:'Test connection'}));
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.getByRole('list', {name:'Connection recovery steps'}).children.length).toBeGreaterThanOrEqual(2);
    expect(screen.queryByText('PRIVATE_REMOTE_INSTRUCTION')).toBeNull();
});

it('preserves a saved private CA by omitting its field on an unrelated save', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: true}});
    vi.mocked(axios.put).mockResolvedValue({data: {...saved, version: 5, enabled: false, trusted_ca_set: true}});
    show();
    fireEvent.click(await screen.findByRole('switch'));
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith(api+'/settings', {expected: 4, enabled: false, origin: saved.origin}));
});
it.each([pem.repeat(9), pem+'\n-----BEGIN PRIVATE KEY-----\nPRIVATE_INPUT\n-----END PRIVATE KEY-----', pem+'x'.repeat(65536)])('refuses over-limit or private-key input before a request', async input => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: false}});
    show();
    fireEvent.change(await screen.findByRole('textbox', {name: 'Trusted CA certificate (PEM)'}), {target: {value: input}});
    expect(screen.getByRole('button', {name: 'Save Changes'})).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent(/public PEM certificate/);
    expect(axios.put).not.toHaveBeenCalled();
});
it('shows a paused error even when saved groups remain selected', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: true}});
    vi.mocked(axios.post).mockResolvedValue({data: {...verified, state:'authentication_failed', enabled_tool_count:0,
        groups:[{id:'inventory_counts',tool_count:2,enabled:true,requires_root:false}]}});
    show();
    fireEvent.click(await screen.findByRole('button', {name:'Test connection'}));
    expect(await screen.findByText("Frogman rejected AVA's access token.")).toBeVisible();
    expect(screen.getByText(/Configuration counts · 2 tools · Selected/)).toBeVisible();
});

it('accepts the actual offered count when only some selected read types are present', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:saved});
    vi.mocked(axios.post).mockResolvedValue({data:{...verified,catalog_tool_count:1,enabled_tool_count:1,
        groups:[{id:'inventory_counts',tool_count:2,enabled:true,requires_root:false}]}});
    show();
    fireEvent.click(await screen.findByRole('button',{name:'Test connection'}));
    expect(await screen.findByText(/1 available read tools/)).toBeVisible();
    expect(screen.getByText(/Configuration counts · 2 tools · Selected/)).toBeVisible();
});

it.each([
    [true, pem], [true, 'subject=SYNTHETIC_PREFIX\n' + pem],
    [true, 'Bag Attributes\n' + pem], [false, pem],
])('shows only locally fixed certificate guidance for the typed certificate error (%s)', async (certificate, input) => {
    vi.mocked(axios.get).mockResolvedValue({data: {...saved, trusted_ca_set: false}});
    vi.mocked(axios.isAxiosError).mockImplementation(value => value?.isAxiosError === true);
    vi.mocked(axios.put).mockRejectedValue({isAxiosError: true, response: {status: 400, data: {detail: {
        code: certificate ? 'invalid_certificate' : 'invalid_origin', message: 'UNTRUSTED_CERT_RESPONSE'}}}});
    show();
    fireEvent.change(await screen.findByRole('textbox', {name: 'Trusted CA certificate (PEM)'}), {target: {value: input}});
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    if (certificate) {
        expect(await screen.findByText('This is not a certificate AVA can read. Copy only the lines from BEGIN CERTIFICATE to END CERTIFICATE.')).toBeVisible();
        expect(screen.queryByText(/could not confirm the saved connection/)).toBeNull();
    } else {
        expect(await screen.findByText(/AVA could not confirm the saved connection/)).toBeVisible();
    }
    expect(screen.getByRole('textbox', {name: 'Trusted CA certificate (PEM)'})).toHaveValue('');
    expect(document.body.innerHTML).not.toContain('UNTRUSTED_CERT_RESPONSE');
    expect(document.body.innerHTML).not.toContain(pem);
});
