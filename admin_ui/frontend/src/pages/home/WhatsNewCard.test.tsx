import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';
// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render as renderBase, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import WhatsNewCard from './WhatsNewCard';


const render=(ui:Parameters<typeof renderBase>[0],options?:Parameters<typeof renderBase>[1])=>renderBase(<ConfirmDialogProvider>{ui}</ConfirmDialogProvider>,options);
const admin = {isAdmin: true, capabilities: ['config.read']};
afterEach(cleanup);
function show(props: Partial<Parameters<typeof WhatsNewCard>[0]> = {}) {
    const dismiss = vi.fn();
    const acknowledgeAgents = vi.fn();
    return {dismiss, acknowledgeAgents, ...render(<MemoryRouter><WhatsNewCard value={{available: true, dismissed: false, pending: {agents: true, asterisk: true, chat: true}}}
        access={admin} named busy={false} dismiss={dismiss} acknowledgeAgents={acknowledgeAgents} {...props}/></MemoryRouter>)};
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
    expect(screen.queryByText(/Sign in with your own named account to link a chat/)).toBeNull();
});
it('offers only destinations allowed by the existing page policy and keeps dismissal admin-only', () => {
    show({access: {isAdmin: false, capabilities: []}});
    expect(screen.queryByRole('link', {name: 'Review your agents'})).toBeNull();
    expect(screen.queryByRole('link', {name: 'Check Asterisk readiness'})).toBeNull();
    expect(screen.getByRole('link', {name: 'Link your own chat'})).toHaveAttribute('href', '/my-chat');
    expect(screen.queryByRole('button', {name: "Hide for all administrators"})).toBeNull();
    expect(screen.queryByText(/Open Agents|Open Asterisk/)).toBeNull();
    expect(screen.queryByText(/administrator to review the agent settings/)).toBeNull();
    expect(screen.queryByText(/administrator to run the Asterisk checks/)).toBeNull();
});
it('confirms global impact before dismissal and prevents another request while busy', async () => {
    const view = show();
    expect(view.dismiss).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: "Hide for all administrators"}));
    expect(view.dismiss).not.toHaveBeenCalled();
    expect(screen.getByText(/Hidden for every administrator/)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Cancel'}));
    expect(view.dismiss).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Hide for all administrators'}));
    fireEvent.click(screen.getByRole('button',{name:'Hide for everyone'}));
    await vi.waitFor(()=>expect(view.dismiss).toHaveBeenCalledOnce());
    cleanup();show({busy: true});
    expect(screen.getByRole('button', {name: "Hide for all administrators"})).toBeDisabled();
});

it('keeps an explicitly completed checklist until an administrator hides it',()=>{
 show({value:{available:true,dismissed:false,pending:{agents:false,asterisk:false,chat:false}}});
 expect(screen.getByText("What's new in 8.0 · all done")).toBeVisible();
 expect(screen.getByText("Every item on this list is complete. Hide it when you are ready; it stays available under Setup → What's new.")).toBeVisible();
 expect(screen.getByRole('list',{name:'8.0 review checklist'}).children).toHaveLength(3);
 expect(screen.getAllByLabelText('Complete')).toHaveLength(3);
 expect(screen.getByRole('button',{name:'Hide for all administrators'})).toBeVisible();
});
it('does not claim unknown checklist state is complete',()=>{show({value:{available:true,dismissed:false}});expect(screen.queryByText(/all done/)).toBeNull();});
it('shows only the remaining actionable pending row', () => {
    show({value: {available: true, dismissed: false, pending: {agents: true, asterisk: false, chat: false}}});
    expect(screen.getByRole('list', {name: '8.0 review checklist'}).children).toHaveLength(1);
    expect(screen.queryByText('Check Asterisk readiness')).toBeNull();
    expect(screen.queryByText('Link your own chat')).toBeNull();
});
it('hides a card whose only pending item is inaccessible', () => {
    show({named: false, value: {available: true, dismissed: false, pending: {agents: false, asterisk: false, chat: true}}});
    expect(screen.queryByText("What's new in 8.0")).toBeNull();
});
it('requires an explicit administrator acknowledgment and disables it while busy', () => {
    const view = show();
    expect(view.acknowledgeAgents).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: 'I have reviewed the agent settings'}));
    expect(view.acknowledgeAgents).toHaveBeenCalledOnce();
    cleanup(); show({busy: true});
    expect(screen.getByRole('button', {name: 'I have reviewed the agent settings'})).toBeDisabled();
    cleanup(); show({access: {isAdmin: false, capabilities: ['config.read']}});
    expect(screen.getByRole('link', {name: 'Review your agents'})).toBeVisible();
    expect(screen.queryByRole('button', {name: 'I have reviewed the agent settings'})).toBeNull();
});

it('retains hidden items and individual done states in read-only Setup mode', () => {
    const {acknowledgeAgents} = show({forceVisible:true, readOnly:true,
        value:{available:true,dismissed:true,pending:{agents:false,asterisk:true,chat:false}}});
    expect(screen.getByRole('link',{name:'Review your agents'})).toBeVisible();
    expect(screen.getAllByLabelText('Complete')).toHaveLength(2);
    expect(screen.queryByRole('button',{name:'I have reviewed the agent settings'})).toBeNull();
    expect(acknowledgeAgents).not.toHaveBeenCalled();
});
