// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { usePreparation, type Selection } from './usePreparation';
import { PrepareFor8View } from './PrepareFor8View';
import { report } from './fixtures/report';
vi.mock('axios');
const deferred = <T,>() => {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>(yes => {
        resolve = yes;
    });
    return { promise, resolve };
};
function Harness({ selection }: { selection: Selection }) {
    const prep = usePreparation(selection);
    return (
        <PrepareFor8View
            {...prep}
            ownBackup={prep.ownBackup}
            onOwnBackupChange={prep.setOwnBackup}
            onCheck={() => {
                void prep.check();
            }}
            onFinish={() => {
                void prep.save();
            }}
        />
    );
}
beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(axios.put).mockResolvedValue({ data: {} });
    vi.mocked(axios.get).mockResolvedValue({ data: report });
    vi.mocked(axios.post).mockResolvedValue({
        data: { id: 'c'.repeat(32), state: 'valid', expires_at: '2026-12-03T12:15:00Z' },
    });
    vi.mocked(axios.isAxiosError).mockImplementation((value): value is any =>
        Boolean(value?.isAxiosError)
    );
});
afterEach(cleanup);
describe('preparation requests', () => {
    it('saves fresh exact body without requiring a backup', async () => {
        render(<Harness selection={{ mode: 'stable', ref: 'v8.0.0' }} />);
        const finish = screen.getByRole('button', { name: 'Finish preparation' });
        await waitFor(() => expect(finish).toBeEnabled());
        expect(axios.put).toHaveBeenCalledWith('/api/upgrade-prep/8/selection', {
            schema_version: 1,
            mode: 'stable',
            ref: 'v8.0.0',
        });
        fireEvent.click(finish);
        await waitFor(() => expect(axios.post).toHaveBeenCalledOnce());
        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(vi.mocked(axios.post).mock.calls[0][1]).toEqual({
            schema_version: 1,
            generation: 'a'.repeat(64),
            own_backup_acknowledged: false,
            request_id: expect.stringMatching(/^[a-f0-9]{32}$/),
        });
        expect(
            vi
                .mocked(axios.get)
                .mock.calls.every(
                    ([url, config]) => url === '/api/upgrade-prep/8' && !config?.params
                )
        ).toBe(true);
    });
    it('serializes A→B→A writes and discards stale results', async () => {
        const first = deferred<any>();
        vi.mocked(axios.put).mockImplementationOnce(() => first.promise);
        const view = render(<Harness selection={{ mode: 'stable', ref: 'v8.0.0' }} />);
        await waitFor(() => expect(axios.put).toHaveBeenCalledTimes(1));
        view.rerender(<Harness selection={{ mode: 'advanced', ref: 'other' }} />);
        view.rerender(<Harness selection={{ mode: 'stable', ref: 'v8.0.0' }} />);
        await act(async () => {
            first.resolve({ data: {} });
        });
        await waitFor(() => expect(axios.put).toHaveBeenCalledTimes(2));
        await waitFor(() =>
            expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeEnabled()
        );
        expect(axios.get).toHaveBeenCalledTimes(1);
    });
    it('never acknowledges own backup when fresh verification succeeds', async () => {
        render(<Harness selection={{ mode: 'stable', ref: 'v8.0.0' }} />);
        await waitFor(() =>
            expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeEnabled()
        );
        fireEvent.click(screen.getByRole('checkbox'));
        vi.mocked(axios.get).mockResolvedValue({
            data: { ...report, backup: { ...report.backup, state: 'verified' } },
        });
        fireEvent.click(screen.getByRole('button', { name: 'Finish preparation' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledOnce());
        expect(vi.mocked(axios.post).mock.calls[0][1]).toMatchObject({
            own_backup_acknowledged: false,
        });
    });
    it.each([
        'Something changed since this check. Check again.',
        'This check has expired. Check again.',
    ])('uses fixed409 copy without retries: %s', async message => {
        vi.mocked(axios.post).mockRejectedValue({
            isAxiosError: true,
            response: { status: 409, data: { detail: message } },
        });
        render(<Harness selection={{ mode: 'main', ref: 'main' }} />);
        await waitFor(() =>
            expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeEnabled()
        );
        fireEvent.click(screen.getByRole('button', { name: 'Finish preparation' }));
        expect(await screen.findByRole('alert')).toHaveTextContent(message);
        expect(axios.post).toHaveBeenCalledOnce();
        expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled();
    });
});
