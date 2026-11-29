// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import TerminalPage from './TerminalPage';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

describe('Terminal page header', () => {
    it('uses the shared page header with a readiness line and keeps the full-height command area', () => {
        Element.prototype.scrollIntoView = vi.fn();
        const { container } = render(<TerminalPage />);
        expect(screen.getByRole('heading', { level: 1, name: 'Terminal' })).toBeVisible();
        expect(document.querySelector('[data-readiness]')).toHaveTextContent('Ready');
        expect(document.querySelector('[data-readiness]')).toHaveTextContent('2 lines');
        expect(screen.getByRole('textbox', { name: 'Command' })).toBeVisible();
        expect(screen.getByRole('button', { name: 'Send command' })).toBeInTheDocument();
        expect((container.firstElementChild as HTMLElement).className).toMatch(/h-\[calc\(100vh-140px\)\]/);
    });
});
