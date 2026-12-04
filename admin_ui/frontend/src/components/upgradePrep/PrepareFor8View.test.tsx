// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PrepareFor8View } from './PrepareFor8View';
import { actionCopy, backupScope, backupWarning, ownBackupLabel } from './presentation';

afterEach(cleanup);
import { report } from './fixtures/report';

describe('Prepare for 8.0', () => {
    it('mounts seven checks, advisory backup and working checks without a web backup launcher', () => {
        const check = vi.fn();
        render(
            <PrepareFor8View
                report={report}
                status="available"
                onCheck={check}
                onFinish={vi.fn()}
            />
        );
        expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(8);
        expect(screen.getByText(backupScope)).toBeInTheDocument();
        expect(screen.getAllByText(backupWarning)).toHaveLength(2);
        expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeEnabled();
        fireEvent.click(screen.getByRole('button', { name: 'Verify completed backup' }));
        expect(check).toHaveBeenCalledOnce();
        expect(screen.queryByRole('button', { name: /Stop AVA/ })).not.toBeInTheDocument();
        expect(screen.queryByText(/verified backup.*required/i)).not.toBeInTheDocument();
        expect(screen.getByRole('link', { name: 'Prepare for 8.0 guide' })).toHaveAttribute(
            'href',
            expect.stringContaining('/blob/release/7.7/')
        );
    });
    it.each(['invalid', 'unavailable'])('keeps an unverified %s backup advisory', reason => {
        render(
            <PrepareFor8View
                report={{ ...report, backup: { ...report.backup!, reason } }}
                status="available"
                onFinish={vi.fn()}
            />
        );
        expect(
            screen.getByText(
                'AVA could not verify this backup. Review the recovery guide or choose your own backup.'
            )
        ).toBeInTheDocument();
        expect(screen.getAllByText(backupWarning)).toHaveLength(2);
        expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeEnabled();
        expect(
            screen.queryByText(/Do not upgrade|verified backup.*required/i)
        ).not.toBeInTheDocument();
    });
    it('records own backup as explicitly not verified and describes its restore', () => {
        const change = vi.fn();
        render(
            <PrepareFor8View
                report={report}
                status="available"
                ownBackup
                onOwnBackupChange={change}
            />
        );
        fireEvent.click(screen.getByLabelText(ownBackupLabel));
        expect(change).toHaveBeenCalledWith(false);
        expect(screen.getByText(/Your own backup \(not verified by AVA\)/)).toBeInTheDocument();
    });
    it('never shows old passes as current or enables finish on unknown vocabulary', () => {
        const view = render(<PrepareFor8View report={report} status="stale" onFinish={vi.fn()} />);
        expect(screen.queryByText('Pass')).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeDisabled();
        view.rerender(
            <PrepareFor8View
                report={{
                    ...report,
                    items: report.items.map(item => ({ ...item, reason: 'UNKNOWN' })),
                }}
                status="available"
                onFinish={vi.fn()}
            />
        );
        expect(screen.getByRole('button', { name: 'Finish preparation' })).toBeDisabled();
    });
    it('shows unavailable release and release-declared account note without inventing conversion', () => {
        render(
            <PrepareFor8View
                report={{
                    ...report,
                    can_record: false,
                    items: report.items.map(item =>
                        item.id === 'target'
                            ? {
                                  ...item,
                                  reason: 'target_readiness_unavailable',
                                  state: 'not_observed',
                                  actions: ['account_migration_not_included'],
                              }
                            : item
                    ),
                }}
                status="available"
            />
        );
        expect(screen.getByText('AVA 8.0 is not available yet.')).toBeInTheDocument();
        expect(screen.getByText(actionCopy.account_migration_not_included)).toBeInTheDocument();
        expect(screen.queryByText(/copies each existing login/)).not.toBeInTheDocument();
        expect(
            screen.getByText(/The command-line tool on the server is checked/)
        ).toHaveTextContent(
            'The command-line tool on the server is checked when you run agent prepare-8.'
        );
        expect(screen.queryByText(/Before upgrading to 8.0, install/)).not.toBeInTheDocument();
    });
});

it('visibly distinguishes the literal preparation command from prose', () => {
    render(<PrepareFor8View />);
    const command = screen.getByText('agent prepare-8');
    expect(command.tagName).toBe('CODE');
    expect(command).toHaveClass('font-mono', 'bg-muted', 'border');
});
