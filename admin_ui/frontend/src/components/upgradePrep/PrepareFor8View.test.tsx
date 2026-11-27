// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PrepareFor8View } from './PrepareFor8View';
import type { PreparationReport } from './types';

afterEach(cleanup);
const localNoon = new Date('2026-11-27T12:00:00Z').toLocaleString(undefined, {
    timeZoneName: 'short',
});
const localMidnight = new Date('2026-11-27T00:00:00Z').toLocaleString(undefined, {
    timeZoneName: 'short',
});
const report: PreparationReport = {
    schema_version: 1,
    can_record: false,
    can_upgrade: false,
    items: [
        {
            id: 'server',
            state: 'pass',
            reason: 'server_available',
            actions: [],
            checked_at: '2026-11-27T12:00:00Z',
        },
        {
            id: 'active_calls',
            state: 'not_observed',
            reason: 'calls_unavailable',
            actions: ['check_calls'],
            checked_at: '2026-11-27T12:00:00Z',
        },
        {
            id: 'target',
            state: 'pass',
            reason: 'target_resolved',
            actions: [],
            checked_at: '2026-11-27T12:00:00Z',
        },
    ],
};

describe('PrepareFor8View presentation boundary', () => {
    it.each(['initial', 'current', 'unknown'] as const)(
        'keeps the release-specific CLI prerequisite visible for %s results without new controls',
        state => {
            const selected =
                state === 'unknown'
                    ? {
                          ...report,
                          items: [
                              {
                                  id: 'accounts' as const,
                                  state: 'pass' as const,
                                  reason: 'UNRECOGNIZED',
                                  actions: [],
                                  checked_at: null,
                              },
                          ],
                      }
                    : report;
            render(
                <PrepareFor8View
                    status={state === 'initial' ? 'initial' : 'available'}
                    report={state === 'initial' ? undefined : selected}
                />
            );
            const guidance = screen.getByText(/Before upgrading to 8.0, install/, {
                selector: 'p',
            });
            expect(guidance.textContent).toContain(
                'CLI version specified in that release’s trusted upgrade instructions'
            );
            expect(screen.getByText('agent users first-password --help')).toBeTruthy();
            expect(guidance.textContent).toContain(
                'Updating the Web UI alone does not update the server’s CLI.'
            );
            expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(7);
            for (const button of screen.getAllByRole('button'))
                expect((button as HTMLButtonElement).disabled).toBe(true);
            expect(screen.queryByRole('checkbox')).toBeNull();
        }
    );
    it('starts with seven numbered checks and no asserted facts or enabled actions', () => {
        render(<PrepareFor8View />);
        expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(7);
        expect(screen.queryByText('Pass')).toBeNull();
        for (const button of screen.getAllByRole('button'))
            expect((button as HTMLButtonElement).disabled).toBe(true);
        expect(screen.queryByRole('button', { name: /^Update/ })).toBeNull();
        expect(screen.getByText(/No backup has been verified/)).toBeTruthy();
    });
    it('shows observed results but never turns release resolution into a record or unknown calls into zero', () => {
        render(<PrepareFor8View report={report} status="available" />);
        expect(screen.getByText('Pass')).toBeTruthy();
        expect(
            screen.getByText(
                /Before upgrading, confirm on the phone system that no calls are active/
            )
        ).toBeTruthy();
        expect(screen.queryByText(/0 active calls/)).toBeNull();
        expect(
            (screen.getByRole('button', { name: 'Finish preparation' }) as HTMLButtonElement)
                .disabled
        ).toBe(true);
        expect(screen.getAllByText(/2026-11-27T12:00:00Z/).length).toBeGreaterThan(0);
    });
    it.each(['stale', 'error', 'loading'] as const)(
        'does not present old passes as current during %s',
        status => {
            render(<PrepareFor8View report={report} status={status} />);
            expect(screen.queryByText('Pass')).toBeNull();
            expect(screen.getAllByText(/Previous check:/).length).toBeGreaterThan(0);
        }
    );
    it('keeps both backup variants disabled without inventing a destination or host command', () => {
        const view = render(<PrepareFor8View backupMethod="web" />);
        expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(true);
        expect(
            (
                screen.getByRole('button', {
                    name: 'Stop AVA and make the backup now',
                }) as HTMLButtonElement
            ).disabled
        ).toBe(true);
        view.rerender(<PrepareFor8View backupMethod="host" />);
        expect(screen.getByText(/interactive host backup/)).toBeTruthy();
        expect(screen.queryByRole('checkbox')).toBeNull();
        expect(screen.queryByText(/sudo|\/tmp\/|\/backup\//)).toBeNull();
    });
    it('explains prospective 8.0 account conversion without claiming 7.7.6 conversion', () => {
        render(<PrepareFor8View />);
        expect(screen.getByText(/This check does not convert accounts/)).toBeTruthy();
        expect(screen.getByText(/same password/)).toBeTruthy();
        expect(
            screen.getByText(/API keys created by the shared admin login stop working/)
        ).toBeTruthy();
    });
    it('associates the disabled consent label and keeps controls out of keyboard activation', () => {
        render(<PrepareFor8View backupMethod="web" />);
        const consent = screen.getByLabelText(
            'I have blocked new calls and current calls have finished'
        );
        expect(consent).toBe(screen.getByRole('checkbox'));
        (consent as HTMLInputElement).focus();
        expect(document.activeElement).not.toBe(consent);
        expect(screen.getByRole('main').className).toContain('w-full');
    });
    it('renders server failure and call observations without converting them into readiness', () => {
        render(
            <PrepareFor8View
                status="available"
                report={{
                    ...report,
                    items: [
                        {
                            id: 'config_agents',
                            state: 'fail',
                            reason: 'config_invalid',
                            actions: ['review_settings'],
                            checked_at: null,
                        },
                        {
                            id: 'active_calls',
                            state: 'attention',
                            reason: 'calls_active',
                            actions: ['wait_for_calls'],
                            checked_at: '2026-11-27T12:00:00Z',
                            counts: { active_calls: 3 },
                        },
                    ],
                }}
            />
        );
        expect(screen.getByText('Needs action')).toBeTruthy();
        expect(
            screen.getByText(
                `3 active calls were reported by the engine at ${localNoon}. Wait until they finish.`
            )
        ).toBeTruthy();
        for (const button of screen.getAllByRole('button'))
            expect((button as HTMLButtonElement).disabled).toBe(true);
    });

    it('explains fixed codes, age and unknown codes without echoing arbitrary server text', () => {
        const view = render(
            <PrepareFor8View
                status="available"
                now={Date.parse('2026-11-27T12:05:00Z')}
                report={report}
            />
        );
        expect(screen.getByText('The server and storage checks are available.')).toBeTruthy();
        expect(screen.getAllByText(/5 minutes ago/).length).toBeGreaterThan(0);
        expect(screen.getByText('Check engine connectivity, then check calls again.')).toBeTruthy();
        view.rerender(
            <PrepareFor8View
                status="available"
                report={{
                    ...report,
                    items: [
                        {
                            ...report.items[0],
                            reason: 'PRIVATE_RAW_TEXT',
                            actions: ['PRIVATE_ACTION'],
                        },
                    ],
                }}
            />
        );
        expect(screen.queryByText(/PRIVATE_/)).toBeNull();
        expect(
            screen.getByText('This result is not understood. Check again before continuing.')
        ).toBeTruthy();
    });
    it.each(['unknown_reason', 'unknown_action'])(
        'never labels an unrecognized %s observation Pass',
        variant => {
            const items = [report.items[0], report.items[2]].map(item => ({
                ...item,
                reason: variant === 'unknown_reason' ? 'toString' : item.reason,
                actions: variant === 'unknown_action' ? ['UNKNOWN_ACTION'] : item.actions,
            }));
            render(<PrepareFor8View status="available" report={{ ...report, items }} />);
            expect(screen.queryByText('Pass')).toBeNull();
            expect(screen.getByText(/8.0 release: Not observed/)).toBeTruthy();
            expect(screen.getByText('Not observed')).toBeTruthy();
            expect(screen.queryByText(/UNKNOWN_ACTION|toString/)).toBeNull();
        }
    );
});

const callsScope =
    "This reads the count from the engine's own status endpoint. Before upgrading, confirm on the phone system that no calls are active; the upgrade asks you to confirm this again.";
it.each([
    {
        state: 'pass' as const,
        reason: 'calls_idle',
        count: 0,
        copy: `No active calls were reported by the engine at ${localNoon}.`,
    },
    {
        state: 'attention' as const,
        reason: 'calls_active',
        count: 2,
        copy: `2 active calls were reported by the engine at ${localNoon}. Wait until they finish.`,
    },
    {
        state: 'not_observed' as const,
        reason: 'calls_unavailable',
        count: undefined,
        copy: "AVA could not read the engine's call count. Check on the phone system that no calls are active before you start.",
    },
])('renders the scoped Active calls contract for $reason', value => {
    render(
        <PrepareFor8View
            status="available"
            report={{
                ...report,
                items: [
                    {
                        id: 'active_calls',
                        state: value.state,
                        reason: value.reason,
                        actions: [],
                        checked_at: '2026-11-27T12:00:00Z',
                        ...(value.count === undefined
                            ? {}
                            : { counts: { active_calls: value.count } }),
                    },
                ],
            }}
        />
    );
    expect(screen.getByRole('heading', { name: '5. Active calls' })).toBeTruthy();
    expect(screen.getByText(value.copy)).toBeTruthy();
    expect(screen.getByText(callsScope)).toBeTruthy();
    expect(screen.queryByText(/safe to upgrade/i)).toBeNull();
    for (const button of screen.getAllByRole('button'))
        expect((button as HTMLButtonElement).disabled).toBe(true);
});
it('keeps the endpoint scope note visible before a check without inventing a call count', () => {
    render(<PrepareFor8View />);
    expect(screen.getByText(callsScope)).toBeTruthy();
    expect(screen.queryByText(/No active calls were reported/)).toBeNull();
});

// This exact serialized response is also compared with the actual backend GET.
import partialReport from './fixtures/partial-report.json';
it('renders the shared partial public report without enabling incomplete actions', () => {
    render(<PrepareFor8View report={partialReport as PreparationReport} status="available" />);
    expect(
        screen.getByText(`No active calls were reported by the engine at ${localMidnight}.`)
    ).toBeTruthy();
    expect(screen.getAllByText('Not checked').length).toBeGreaterThanOrEqual(4);
    for (const button of screen.getAllByRole('button'))
        expect((button as HTMLButtonElement).disabled).toBe(true);
});

it('renders the call advisory with browser-local time and zone, retaining exact metadata', () => {
    const local = vi
        .spyOn(Date.prototype, 'toLocaleString')
        .mockReturnValue('27 Nov 2026, 4:00 AM PST');
    try {
        render(<PrepareFor8View report={partialReport as PreparationReport} status="available" />);
        expect(
            screen.getByText(
                'No active calls were reported by the engine at 27 Nov 2026, 4:00 AM PST.'
            )
        ).toBeTruthy();
        expect(local).toHaveBeenCalledWith(undefined, { timeZoneName: 'short' });
        expect(screen.getAllByText(/2026-11-27T00:00:00Z/).length).toBeGreaterThan(0);
    } finally {
        local.mockRestore();
    }
});
