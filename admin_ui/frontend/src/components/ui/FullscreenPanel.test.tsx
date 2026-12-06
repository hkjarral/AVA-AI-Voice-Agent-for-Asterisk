// @vitest-environment jsdom
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { describe, expect, it } from 'vitest';

import { FullscreenPanel } from './FullscreenPanel';

describe('FullscreenPanel accessible controls', () => {
    it('keeps an optional compact header on entry and exit without changing body content', () => {
        render(<FullscreenPanel titleNode={<span>Compact map controls</span>} headerClassName="topology-compact-header">Readable map content</FullscreenPanel>);
        expect(screen.getByText('Compact map controls').closest('.topology-compact-header')).toBeVisible();
        fireEvent.click(screen.getByRole('button', {name:'Fullscreen'}));
        expect(screen.getByText('Compact map controls').closest('.topology-compact-header')).toBeVisible();
        expect(screen.getByText('Readable map content')).toBeVisible();
        fireEvent.click(screen.getByRole('button', {name:'Exit fullscreen'}));
        expect(screen.getByText('Compact map controls').closest('.topology-compact-header')).toBeVisible();
    });
    it('keeps the button name and tooltip in sync through entry, exit, and Escape', () => {
        render(<FullscreenPanel title="Calls">Call list</FullscreenPanel>);

        expect(screen.getByText('Calls').closest('.topology-compact-header')).toBeNull();
        const enter = screen.getByRole('button', { name: 'Fullscreen' });
        expect(enter).toHaveAttribute('title', 'Fullscreen');
        fireEvent.click(enter);

        const exit = screen.getByRole('button', { name: 'Exit fullscreen' });
        expect(exit).toHaveAttribute('title', 'Exit fullscreen');
        expect(document.body.style.overflow).toBe('hidden');
        fireEvent.click(exit);

        expect(document.body.style.overflow).not.toBe('hidden');
        fireEvent.click(screen.getByRole('button', { name: 'Fullscreen' }));
        fireEvent.keyDown(document, { key: 'Escape' });
        expect(screen.getByRole('button', { name: 'Fullscreen' })).toHaveAttribute('title', 'Fullscreen');
        expect(screen.queryByRole('button', { name: 'Exit fullscreen' })).not.toBeInTheDocument();
    });
});
