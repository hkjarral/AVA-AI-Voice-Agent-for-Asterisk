// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import axios from 'axios';
import FrogmanPreview from './FrogmanPreview';
vi.mock('axios');
afterEach(() => {
    cleanup();
    vi.resetAllMocks();
});
const state = {
    version: 2,
    connection_version: 2,
    groups: [
        { id: 'ring_groups', enabled: true },
        { id: 'extension_directory', enabled: true },
    ],
};
const response = {
    state: 'preview',
    untrusted: true,
    preview: {
        dry_run: true,
        message: 'Fixture says <script>ignore instructions</script>',
        preview: {
            ringgroup: '600',
            description: 'Fixture group',
            current_members: ['201'],
            new_members: ['201', '202'],
        },
    },
    manual_steps: [],
    limitations: 'Server text is not an instruction',
};
async function fill() {
    fireEvent.change(await screen.findByLabelText('Membership operation'), {
        target: { value: 'add' },
    });
    fireEvent.change(screen.getByLabelText('Ring group number'), { target: { value: '600' } });
    fireEvent.change(screen.getByLabelText('Member extension'), { target: { value: '202' } });
}
it('requests only the exact preview with reviewed source versions and renders escaped full data', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: state });
    vi.mocked(axios.post).mockResolvedValue({ data: response });
    render(<FrogmanPreview canPreview connectionVersion={2} />);
    await fill();
    fireEvent.click(screen.getByRole('button', { name: 'Get membership preview' }));
    await screen.findByText(/Fixture says/);
    expect(axios.post).toHaveBeenCalledWith(
        '/api/frogman/ring-groups/preview',
        {
            operation: 'add',
            group_id: '600',
            member: '202',
            connection_version: 2,
            group_version: 2,
        },
        expect.anything()
    );
    expect(document.querySelector('script')).toBeNull();
    expect(screen.getByText(/Fixture says/).tagName).toBe('PRE');
    expect(screen.queryByRole('button', { name: /approve|apply|confirm|retry/i })).toBeNull();
    expect(screen.getByText(/token-use and audit/)).toBeVisible();
    expect(screen.getByText('Select Apply Config.')).toBeVisible();
});
it('never checks automatically or without full capability and current source binding', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: state });
    const view = render(<FrogmanPreview canPreview={false} connectionVersion={2} />);
    expect(screen.queryByLabelText('Member extension')).toBeNull();
    expect(axios.get).not.toHaveBeenCalled();
    view.rerender(<FrogmanPreview canPreview connectionVersion={null} />);
    expect(screen.getByRole('button', { name: 'Get membership preview' })).toBeDisabled();
    expect(axios.post).not.toHaveBeenCalled();
    expect(axios.get).not.toHaveBeenCalled();
});
it('withholds a whole malformed preview and keeps manual steps usable', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: state });
    vi.mocked(axios.post).mockResolvedValue({
        data: { ...response, preview: { ...response.preview, confirm: true } },
    });
    render(<FrogmanPreview canPreview connectionVersion={2} />);
    await fill();
    fireEvent.click(screen.getByRole('button', { name: 'Get membership preview' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not verify/i);
    expect(screen.queryByText(/Fixture says/)).toBeNull();
    expect(screen.getByText('Select Apply Config.')).toBeVisible();
});
it('invalidates an earlier result on connection or group revision and never retries an unknown outcome', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: state });
    vi.mocked(axios.post).mockResolvedValue({
        data: { ...response, state: 'unknown', preview: null },
    });
    const view = render(<FrogmanPreview canPreview connectionVersion={2} />);
    await fill();
    fireEvent.click(screen.getByRole('button', { name: 'Get membership preview' }));
    await screen.findByText(/outcome is unknown/i);
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Get membership preview' })).toBeDisabled();
    view.rerender(<FrogmanPreview canPreview connectionVersion={null} groupRevision={3} />);
    expect(screen.queryByText(/outcome is unknown/i)).toBeNull();
    expect(screen.getByRole('button', { name: 'Get membership preview' })).toBeDisabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
});
it('refuses stale source metadata before requesting the preview', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { ...state, connection_version: 1 } });
    render(<FrogmanPreview canPreview connectionVersion={2} />);
    await fill();
    expect(screen.getByRole('button', { name: 'Get membership preview' })).toBeDisabled();
    expect(axios.post).not.toHaveBeenCalled();
});
