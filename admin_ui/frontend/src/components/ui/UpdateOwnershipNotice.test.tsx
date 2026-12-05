// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { UpdateOwnershipNotice } from './UpdateOwnershipNotice';
afterEach(cleanup);

it('uses the shared labelled select and keeps recovery stage selection explicit', () => {
    render(<UpdateOwnershipNotice />);
    const select = screen.getByRole('combobox', { name: 'Recovery target' });
    expect(select.id).not.toBe('');
    expect(document.querySelector(`label[for="${select.id}"]`)).toHaveTextContent('Recovery target');
    expect(select).toHaveClass('border-input', 'focus-visible:ring-2');
    expect(select).toHaveValue('');
    expect(screen.queryByRole('button', { name: 'Copy recovery command template' })).not.toBeInTheDocument();
    fireEvent.change(select, { target: { value: '7.7.6' } });
    expect(screen.getByRole('button', { name: 'Copy recovery command template' })).toBeEnabled();
    fireEvent.change(select, { target: { value: '' } });
    expect(screen.queryByRole('button', { name: 'Copy recovery command template' })).not.toBeInTheDocument();
});

it('preserves the inferred first-hop target and allows the major-upgrade choice', () => {
    render(<UpdateOwnershipNotice targetRef="v7.7.6" />);
    const select = screen.getByRole('combobox', { name: 'Recovery target' });
    expect(select).toHaveValue('7.7.6');
    fireEvent.change(select, { target: { value: '8' } });
    expect(select).toHaveValue('8');
    expect(screen.getByRole('button', { name: 'Copy recovery command template' })).toBeEnabled();
});
