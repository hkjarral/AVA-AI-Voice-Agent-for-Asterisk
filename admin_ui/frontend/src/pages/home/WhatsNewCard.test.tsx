// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import WhatsNewCard from './WhatsNewCard';

const admin = {isAdmin: true, capabilities: ['config.read']};
afterEach(cleanup);
function show(props: Partial<Parameters<typeof WhatsNewCard>[0]> = {}) {
    const dismiss = vi.fn();
    return {dismiss, ...render(<MemoryRouter><WhatsNewCard value={{available: true, dismissed: false}}
        access={admin} named busy={false} dismiss={dismiss} {...props}/></MemoryRouter>)};
}
it('numbers three actions and uses the authorized canonical destinations without claiming upgrade success', () => {
    show();
    expect(screen.getByText("What's new in 8.0")).toBeVisible();
    const checklist = screen.getByRole('list', {name: '8.0 review checklist'});
    expect(checklist.tagName).toBe('OL');
    expect(checklist.children).toHaveLength(3);
    expect(screen.getByRole('link', {name: 'Review your agents'})).toHaveAttribute('href', '/agents');
    expect(screen.getByRole('link', {name: 'Check Asterisk readiness'})).toHaveAttribute('href', '/asterisk');
    expect(screen.getByRole('link', {name: 'Link your own chat'})).toHaveAttribute('href', '/my-chat');
    expect(screen.queryByText(/Explore the 8.0 workspace|Upgrade complete/)).toBeNull();
    expect(screen.queryByText(/Upgrade successful/)).toBeNull();
});
it.each([{available: false, dismissed: false}, {available: true, dismissed: true}])('does not replace fresh setup or resurrect a dismissal', value => {
    show({value});
    expect(screen.queryByText("What's new in 8.0")).toBeNull();
});
it('withholds own-chat linking from the recovery login', () => {
    show({named: false});
    expect(screen.queryByRole('link', {name: 'Link your own chat'})).toBeNull();
    expect(screen.getByText(/Sign in with your own named account to link a chat/)).toBeVisible();
});
it('offers only destinations allowed by the existing page policy and keeps dismissal admin-only', () => {
    show({access: {isAdmin: false, capabilities: []}});
    expect(screen.queryByRole('link', {name: 'Review your agents'})).toBeNull();
    expect(screen.queryByRole('link', {name: 'Check Asterisk readiness'})).toBeNull();
    expect(screen.getByRole('link', {name: 'Link your own chat'})).toHaveAttribute('href', '/my-chat');
    expect(screen.queryByRole('button', {name: "Dismiss what's new"})).toBeNull();
    expect(screen.queryByText(/Open Agents|Open Asterisk/)).toBeNull();
    expect(screen.getByText(/administrator to review the agent settings/)).toBeVisible();
    expect(screen.getByText(/administrator to run the Asterisk checks/)).toBeVisible();
});
it('dismisses only when explicitly requested and prevents another request while busy', () => {
    const view = show();
    expect(view.dismiss).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: "Dismiss what's new"}));
    expect(view.dismiss).toHaveBeenCalledOnce();
    cleanup();show({busy: true});
    expect(screen.getByRole('button', {name: "Dismiss what's new"})).toBeDisabled();
});
