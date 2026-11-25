// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { SecretInput } from './SecretInput';

afterEach(() => {cleanup();vi.restoreAllMocks();});

it('requires an explicit replacement and never puts a stored marker in an input', () => {
    const onChange = vi.fn();
    render(<SecretInput name="OPENAI_API_KEY" value={{ set: true }} onChange={onChange} />);
    expect(screen.getByText('Set')).toBeInTheDocument();
    expect(screen.queryByDisplayValue(/.+/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /replace/i }));
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('OPENAI_API_KEY'), { target: { value: 'replacement' } });
    expect(onChange).toHaveBeenCalledExactlyOnceWith('replacement');
});


it('offers Add for an unset saved marker and focuses an empty editor without sending a placeholder', () => {
    const onChange=vi.fn();
    render(<SecretInput name="GOOGLE_API_KEY" label="Google API Key" value={{set:false}} onChange={onChange}/>);
    expect(screen.getByText('Not set')).toBeVisible();
    expect(screen.queryByRole('button',{name:'Replace Google API Key'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Add Google API Key'}));
    const input=screen.getByLabelText('Google API Key');
    expect(input).toHaveValue('');
    expect(input).toHaveAttribute('type','password');
    expect(input).toHaveFocus();
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.change(input,{target:{value:'invented-new-key'}});
    expect(onChange).toHaveBeenCalledExactlyOnceWith('invented-new-key');
});

it.each(['','invented-unsaved-key'])('preserves a literal unsaved editor without a false saved-secret action', value => {
    const onChange=vi.fn();
    render(<SecretInput name="key" value={value} onChange={onChange}/>);
    expect(screen.getByLabelText('key')).toHaveValue(value);
    expect(screen.queryByRole('button',{name:/Add|Replace/})).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
});

it('returns to Replace once a typed value is accepted as a saved marker', async () => {
    const onChange=vi.fn();
    const view=render(<SecretInput name="key" value="invented-unsaved-key" onChange={onChange}/>);
    view.rerender(<SecretInput name="key" value={{set:true}} onChange={onChange}/>);
    expect(await screen.findByRole('button',{name:'Replace key'})).toBeVisible();
    expect(screen.queryByDisplayValue('invented-unsaved-key')).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
});

it('does not carry an open replacement editor into another secret field', async () => {
    const onChange=vi.fn();
    const view=render(<SecretInput name="first" value={{set:true}} onChange={onChange}/>);
    fireEvent.click(screen.getByRole('button',{name:'Replace first'}));
    view.rerender(<SecretInput name="second" value={{set:false}} onChange={onChange}/>);
    await waitFor(() => expect(screen.getByRole('button',{name:'Add second'})).toBeVisible());
    expect(screen.queryByLabelText('first')).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
});

it('keeps an explicitly cleared literal value as an explicit empty change', () => {
    const onChange=vi.fn();
    render(<SecretInput name="key" value="invented-unsaved-key" onChange={onChange}/>);
    fireEvent.change(screen.getByLabelText('key'),{target:{value:''}});
    expect(onChange).toHaveBeenCalledExactlyOnceWith('');
});
