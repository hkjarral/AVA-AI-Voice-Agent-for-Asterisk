// @ts-expect-error Node's built-ins are available to Vitest.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const css: string = readFileSync(new URL('../index.css', import.meta.url), 'utf8');

// WCAG relative luminance, starting from the HSL channels used by Tailwind.
function luminance(body: string, name: string) {
    const value = body.match(new RegExp('--' + name + ':\\s*([\\d.]+) ([\\d.]+)% ([\\d.]+)%;'));
    if (!value) throw new Error('Missing HSL token --' + name);
    const [h, sPercent, lPercent] = value.slice(1).map(Number);
    const l = lPercent / 100;
    const chroma = sPercent / 100 * Math.min(l, 1 - l);
    const channels = [0, 8, 4].map(n => {
        const k = (n + h / 30) % 12;
        const c = l - chroma * Math.max(-1, Math.min(k - 3, 9 - k, 1));
        return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}

describe.each([':root', '.dark'])('%s palette', selector => {
    const body = css.split(selector + ' {')[1].split('}')[0];
    it.each([
        ['accent-brand-foreground', 'accent-brand'], ['accent-brand-text', 'accent-brand-muted'],
        ['success', 'success-muted'], ['danger', 'danger-muted'], ['info', 'info-muted'],
        ['foreground', 'surface-1'], ['foreground', 'surface-2'],
        ['muted-foreground', 'surface-1'], ['muted-foreground', 'surface-2'],
    ])('keeps %s legible on %s', (fg, bg) => {
        const [a, b] = [luminance(body, fg), luminance(body, bg)].sort((x, y) => y - x);
        expect((a + 0.05) / (b + 0.05)).toBeGreaterThanOrEqual(4.5);
    });
});
