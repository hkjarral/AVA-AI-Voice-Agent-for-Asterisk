// @vitest-environment jsdom
import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { useState } from 'react';
import { YamlEditor } from './YamlEditor';

const startup = vi.fn();
vi.mock('@monaco-editor/react', () => ({
    default: () => <div>Syntax highlighting ready</div>,
}));

function Draft() {
    const [value, set] = useState('voice: automatic');
    return <YamlEditor loadHighlight={startup} value={value} onChange={set} readOnly={false}/>;
}

it('mounts Monaco only after local configuration is ready', async () => {
    let resolve!: () => void;
    startup.mockReturnValue(new Promise<void>(done => { resolve = done; }));
    render(<Draft/>);
    expect(screen.queryByText('Syntax highlighting ready')).toBeNull();
    await act(async () => resolve());
    expect(screen.getByText('Syntax highlighting ready')).toBeTruthy();
});

it('keeps a draft editable without the syntax editor and preserves its edits if startup later succeeds', async () => {
    let resolve!: () => void;
    startup.mockReturnValue(new Promise<void>(done => { resolve = done; }));
    render(<Draft/>);
    const editor = screen.getByRole('textbox', {name:'YAML editor'});
    fireEvent.change(editor, {target:{value:'voice: desk'}});
    await act(async () => resolve());
    expect((editor as HTMLTextAreaElement).value).toBe('voice: desk');
    expect(screen.queryByText('Syntax highlighting ready')).toBeNull();
});

it('announces a failed or stalled syntax editor while allowing normal edits', async () => {
    vi.useFakeTimers();
    try {
        startup.mockReturnValue(new Promise(() => {}));
        const {unmount} = render(<Draft/>);
        await act(async () => vi.advanceTimersByTime(5000));
        expect(screen.getByRole('status').textContent).toMatch(/plain text/i);
        unmount();
        startup.mockRejectedValue(new Error('offline'));
        render(<Draft/>);
        await act(async () => {});
        expect(screen.getByRole('status').textContent).toMatch(/plain text/i);
        fireEvent.change(screen.getByRole('textbox', {name:'YAML editor'}),{target:{value:'voice: local'}});
        expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe('voice: local');
    } finally { vi.useRealTimers(); }
});
