// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { ConfirmDialogProvider, useConfirmDialog } from './useConfirmDialog';

it('requires an explicit decision and resolves cancellation only once', async () => {
    const resolved = vi.fn();
    const Launch = () => {
        const { confirm } = useConfirmDialog();
        return <button onClick={() => void confirm({ title: 'Delete item?', description: 'This removes the selected item.' }).then(resolved)}>Open</button>;
    };
    render(<ConfirmDialogProvider><Launch /></ConfirmDialogProvider>);
    fireEvent.click(screen.getByRole('button', { name: 'Open' }));
    const dialog = await screen.findByRole('alertdialog');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    fireEvent.pointerDown(document.body);
    expect(screen.getByRole('alertdialog')).toBeInTheDocument();
    expect(resolved).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(resolved).toHaveBeenCalledExactlyOnceWith(false));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
});


afterEach(cleanup);
it.each([3, 0, null])('explains calls in progress for a restart impact of %s', async callsInProgress => {
    const resolved = vi.fn();
    function Launch() {
        const {confirm} = useConfirmDialog();
        return <button onClick={() => void confirm({title: 'Restart AI Engine?', description: 'Applies saved settings.',
            impact: {containers: ['ai_engine'], callsInProgress, downtime: 'A few seconds'}}).then(resolved)}>Open</button>;
    }
    render(<ConfirmDialogProvider><Launch/></ConfirmDialogProvider>);
    fireEvent.click(screen.getByRole('button', {name: 'Open'}));
    await screen.findByRole('alertdialog');
    const figure = screen.getByText(callsInProgress === null ? 'Unknown' : String(callsInProgress));
    if (callsInProgress) expect(figure).toHaveClass('text-destructive');
    fireEvent.focus(screen.getByRole('button', {name: 'Calls in progress help'}));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Calls on this server that a restart would drop.');
    expect(resolved).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: 'Cancel'}));
    await waitFor(() => expect(resolved).toHaveBeenCalledExactlyOnceWith(false));
});
