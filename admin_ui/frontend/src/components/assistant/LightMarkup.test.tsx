// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import LightMarkup from './LightMarkup';

it('renders the chat style bold and dash list, and leaves other text plain', () => {
    const { container } = render(<LightMarkup text={'*5 calls* today, 2 * 3 rows.\n- 4 answered\n- *1* missed\nsnake_case stays'} />);
    expect(screen.getByText('5 calls').tagName).toBe('STRONG');
    expect(container.querySelectorAll('li')).toHaveLength(2);
    expect(container.querySelector('li strong')?.textContent).toBe('1');
    expect(container.textContent).toContain('2 * 3 rows.');
    expect(screen.getByText('snake_case stays').tagName).toBe('P');
});

it('keeps a plain answer as one paragraph', () => {
    const { container } = render(<LightMarkup text={'A draft is ready.\nSecond line.'} />);
    expect(container.children).toHaveLength(1);
    expect(container.firstElementChild?.tagName).toBe('P');
    expect(container.textContent).toBe('A draft is ready.\nSecond line.');
});
