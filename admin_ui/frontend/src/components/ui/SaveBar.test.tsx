// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, fireEvent, render, screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {toast} from 'sonner';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import type {SaveResult} from '../../hooks/useSettingsForm';
import {SaveBar} from './SaveBar';
import {clearActivity, getActivity} from './notify';

beforeEach(()=>{clearActivity();});
afterEach(()=>{toast.dismiss();cleanup();vi.useRealTimers();});
const settle=async()=>{await act(async()=>{vi.advanceTimersByTime(50);});};

describe('settings actions', () => {
    const actions = {onSave:vi.fn(), onReset:vi.fn()};
    const bar = (props: Partial<React.ComponentProps<typeof SaveBar>>) =>
        <MemoryRouter><SaveBar {...actions} dirty={false} saving={false} {...props}/></MemoryRouter>;
    it.each([
        [[], 'Applies immediately'],
        [[{kind:'hot_reload' as const, target:'ai_engine'}], 'Applies to new calls'],
        [[{kind:'restart' as const, target:'ai_engine', waitsForCalls:true}], 'Restart needed, waits for active calls'],
        [[{kind:'restart' as const, target:'admin_ui'}], 'Restart needed'],
    ] as const)('explains the confirmed apply plan in the saved toast, not the header row', async (steps, message) => {
        vi.useFakeTimers();
        const view = render(bar({}));
        const row = screen.getByRole('button', {name:'Save Changes'}).parentElement!;
        view.rerender(bar({lastResult:{applyPlan:{steps:[...steps]}}}));
        await settle();
        expect(screen.getByRole('status')).toHaveTextContent(`Saved · ${message}`);
        expect(row).not.toHaveTextContent(message);
        expect(row.children).toHaveLength(1);
        expect(screen.getByRole('button', {name:'Save Changes'})).toBeDisabled();
        expect(getActivity().entries).toEqual([]);
    });
    it('renders nothing for a list receipt and announces a shared result once', async () => {
        vi.useFakeTimers();
        const result: SaveResult = {revision:9};
        const page = (value?: SaveResult) => <MemoryRouter>
            <div data-testid="list"><SaveBar {...actions} receiptOnly dirty={false} saving={false} lastResult={value}/></div>
            <SaveBar {...actions} dirty={false} saving={false} lastResult={value}/></MemoryRouter>;
        const view = render(page());
        view.rerender(page(result));
        await settle();
        expect(screen.getByTestId('list')).toBeEmptyDOMElement();
        expect(screen.getAllByRole('link', {name:'Recorded in Change History'})).toHaveLength(1);
        expect(screen.getByRole('link')).toHaveAttribute('href', '/changes?rev=9');
    });
    it('reports a failed save as a recorded error toast and keeps edits actionable', async () => {
        vi.useFakeTimers();
        const view = render(bar({dirty:true, error:new Error('Could not reach Admin')}));
        await settle();
        expect(screen.getByRole('alert')).toHaveTextContent('Could not reach Admin');
        expect(screen.getByRole('button', {name:'Save Changes'}).parentElement).not.toHaveTextContent('Could not reach Admin');
        expect(getActivity().entries.map(entry => entry.message)).toEqual(['Could not reach Admin']);
        fireEvent.click(screen.getByRole('button', {name:'Save Changes'}));
        fireEvent.click(screen.getByRole('button', {name:'Reset'}));
        expect(actions.onSave).toHaveBeenCalledOnce();
        expect(actions.onReset).toHaveBeenCalledOnce();
        view.rerender(bar({lastResult:{}}));
        await settle();
        expect(screen.queryByRole('link')).toBeNull();
        view.rerender(bar({lastResult:{revision:123}}));
        await settle();
        expect(screen.getByRole('link', {name:'Recorded in Change History'})).toHaveAttribute('href', '/changes?rev=123');
    });
});
