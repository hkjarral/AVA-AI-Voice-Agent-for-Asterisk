// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import AgentInstallState, { agentNeedsRetry } from './AgentInstallState';
vi.mock('./HostNetworkCause', () => ({default: () => null}));
afterEach(cleanup);
it('shows an intentionally disabled agent lane as off and never offers repair', () => {
    const agent = {status: 'offline', lane: 'off' as const};
    render(<AgentInstallState agent={agent}/>);
    expect(screen.getByText('Agent lane: off')).toBeVisible();
    expect(agentNeedsRetry(agent)).toBe(false);
    expect(screen.queryByRole('alert')).toBeNull();
});
it('repairs an enabled stale lane without treating Tools routing policy as readiness', () => {
    const agent = {status: 'offline'};
    render(<AgentInstallState agent={agent}/>);
    expect(screen.getByText('Agent: offline')).toBeVisible();
    expect(agentNeedsRetry(agent)).toBe(true);
});
it('keeps the legacy absent-lane rendering when intent is unknown', () => {
    expect(agentNeedsRetry({status: 'not_installed',lane:'unknown'})).toBe(true);
});
it('keeps unknown lane status identical to legacy status and never infers off from a stale heartbeat', () => {
    render(<AgentInstallState agent={{status:'offline',lane:'unknown'}}/>);
    expect(screen.getByText('Agent: offline')).toBeVisible();
    expect(screen.queryByText('Agent lane: off')).toBeNull();
});
it('does not claim the bot is on when Docker renders only module status', () => {
    render(<AgentInstallState compact agent={{status:'offline',lane:'enabled',install_error:'failed'}}/>);
    expect(screen.getByText('Agent: offline')).toBeVisible();
    expect(screen.queryByRole('alert')).toBeNull();
});
