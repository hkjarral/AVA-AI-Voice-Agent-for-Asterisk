// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useLayoutEffect } from 'react';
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

it('keeps the credential label off the masked action and bound to the password editor through help and reload', async () => {
    const onChange=vi.fn();
    const view=render(<SecretInput name="SALES_PROVIDER_CREDENTIAL" value={{set:true}} tooltip="Replace the saved provider credential." onChange={onChange}/>);
    const label=Array.from(document.querySelectorAll('label')).find(label=>label.textContent==='SALES_PROVIDER_CREDENTIAL')!;
    const action=screen.getByRole('button',{name:'Replace SALES_PROVIDER_CREDENTIAL'});
    expect(label.control).toBeNull();
    expect(action.id).not.toBe(label.htmlFor);
    fireEvent.focus(screen.getByRole('button',{name:/help/i}));
    expect(label.control).toBeNull();
    fireEvent.click(action);
    const input=screen.getByLabelText('SALES_PROVIDER_CREDENTIAL');
    expect(input).toBeInstanceOf(HTMLInputElement);
    expect(input).toHaveAttribute('type','password');
    expect(label.control).toBe(input);
    expect(document.querySelectorAll('[id="'+input.id+'"]')).toHaveLength(1);
    fireEvent.focus(screen.getByRole('button',{name:/help/i}));
    expect(label.control).toBe(input);
    fireEvent.change(input,{target:{value:'synthetic-replacement'}});
    expect(onChange).toHaveBeenCalledExactlyOnceWith('synthetic-replacement');
    // Accepting a new marker after a literal edit remasks the editor.
    view.rerender(<SecretInput name="SALES_PROVIDER_CREDENTIAL" value="synthetic-replacement" tooltip="Replace the saved provider credential." onChange={onChange}/>);
    view.rerender(<SecretInput name="SALES_PROVIDER_CREDENTIAL" value={{set:true}} tooltip="Replace the saved provider credential." onChange={onChange}/>);
    await waitFor(()=>expect(screen.queryByDisplayValue('synthetic-replacement')).toBeNull());
    expect(label.control).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Replace SALES_PROVIDER_CREDENTIAL'}));
    expect(label.control).toBe(screen.getByLabelText('SALES_PROVIDER_CREDENTIAL'));
});

it('honors an explicit editor ID and keeps caption/action IDs distinct across credentials', () => {
    render(<><SecretInput id="sales-key" name="SALES_PROVIDER_CREDENTIAL" value={{set:true}} onChange={vi.fn()}/><SecretInput name="OPENAI_API_KEY" value={{set:false}} onChange={vi.fn()}/></>);
    const sales=Array.from(document.querySelectorAll('label')).find(label=>label.textContent==='SALES_PROVIDER_CREDENTIAL')!;
    expect(sales.htmlFor).toBe('sales-key');
    fireEvent.click(screen.getByRole('button',{name:'Replace SALES_PROVIDER_CREDENTIAL'}));
    expect(screen.getByLabelText('SALES_PROVIDER_CREDENTIAL')).toHaveAttribute('id','sales-key');
    expect(sales.control).toBe(screen.getByLabelText('SALES_PROVIDER_CREDENTIAL'));
    const ids=Array.from(document.querySelectorAll('[id]')).map(element=>element.id);
    expect(new Set(ids).size).toBe(ids.length);
});


it.each([true, false])('keeps an explicit %s marker edit opened before passive effects flush', set => {
    const onChange = vi.fn();
    const action = set ? 'Replace' : 'Add';
    function OpenOnCommit() {
        useLayoutEffect(() => {
            // The DOM is committed before passive effects run. An explicit
            // edit request must not be overwritten by a stale marker reset.
            screen.getByRole('button', {name: action + ' RACE_KEY'}).click();
        }, []);
        return <SecretInput name="RACE_KEY" value={{set}} onChange={onChange}/>;
    }
    render(<OpenOnCommit/>);
    const input = screen.getByLabelText('RACE_KEY');
    expect(input).toHaveAttribute('type', 'password');
    expect(input).toHaveValue('');
    expect(input).toHaveFocus();
    expect(onChange).not.toHaveBeenCalled();
    const label = Array.from(document.querySelectorAll('label')).find(label => label.textContent === 'RACE_KEY')!;
    expect(label.control).toBe(input);
    fireEvent.change(input, {target: {value: 'synthetic-replacement'}});
    expect(onChange).toHaveBeenCalledExactlyOnceWith('synthetic-replacement');
});
