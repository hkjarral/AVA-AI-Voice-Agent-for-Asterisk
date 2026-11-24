// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent, render, screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {describe, expect, it, vi} from 'vitest';
import {SaveBar} from './SaveBar';

describe('settings actions', () => {
    const actions = {onSave:vi.fn(), onReset:vi.fn()};
    it.each([
        [[], 'Applies immediately'],
        [[{kind:'hot_reload' as const, target:'ai_engine'}], 'Applies to new calls'],
        [[{kind:'restart' as const, target:'ai_engine', waitsForCalls:true}], 'Restart needed, waits for active calls'],
        [[{kind:'restart' as const, target:'admin_ui'}], 'Restart needed'],
    ] as const)('explains the confirmed apply plan', (steps, message) => {
        render(<MemoryRouter><SaveBar {...actions} dirty={false} saving={false} lastResult={{applyPlan:{steps:[...steps]}}} /></MemoryRouter>);
        expect(screen.getByText(message)).toBeInTheDocument();
        expect(screen.getByRole('button', {name:'Save Changes'})).toBeDisabled();
    });
    it('shows the confirmed receipt on the resource list after its editor closes', () => {
        render(<MemoryRouter><SaveBar {...actions} receiptOnly dirty={false} saving={false} lastResult={{revision:9}} /></MemoryRouter>);
        expect(screen.getByRole('link')).toHaveAttribute('href', '/changes?rev=9');
        expect(screen.queryByRole('button')).toBeNull();
    });
    it('keeps failed edits actionable and links only a confirmed revision', () => {
        const bar = (props: Partial<React.ComponentProps<typeof SaveBar>>) =>
            <MemoryRouter><SaveBar {...actions} dirty saving={false} {...props}/></MemoryRouter>;
        const view = render(bar({error:new Error('Could not reach Admin')}));
        expect(screen.getByRole('alert')).toHaveTextContent('Could not reach Admin');
        fireEvent.click(screen.getByRole('button', {name:'Save Changes'}));
        fireEvent.click(screen.getByRole('button', {name:'Reset'}));
        expect(actions.onSave).toHaveBeenCalledOnce();
        expect(actions.onReset).toHaveBeenCalledOnce();
        view.rerender(bar({dirty:false, lastResult:{}}));
        expect(screen.queryByRole('link')).toBeNull();
        view.rerender(bar({dirty:false, lastResult:{revision:123}}));
        expect(screen.getByRole('link', {name:'Recorded in Change History'})).toHaveAttribute('href', '/changes?rev=123');
    });
});
