// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { PeriodChips } from './PeriodChips';
it('exposes one selected period, reports only explicit selections and carries no help glyph', () => {
    const change = vi.fn();
    render(
        <PeriodChips
            label="Synthetic period"
            value="all"
            options={[
                { value: 'all', label: 'All' },
                { value: '7d', label: '7d' },
            ]}
            onChange={change}
        />
    );
    expect(change).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'All' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: '7d' }));
    expect(change).toHaveBeenCalledWith('7d');
    expect(screen.queryByRole('button', { name: /help/ })).toBeNull();
});
