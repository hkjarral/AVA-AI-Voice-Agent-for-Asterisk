import { expect, it } from 'vitest';
import { qrMatrix } from './qrCode';

// Output for these inputs was decoded with an independent QR reader while writing the encoder; these checks pin its structure.
it.each([
    ['hi', 21],
    ['https://wa.me/15550100?text=AVA-4K7Q', 29],
    ['https://t.me/frontdesk_ava_bot?start=avl_Ab3dEf9hIjK1mN0pQr', 33],
    ['x'.repeat(150), 49],
])('picks the smallest version that fits %s', (text, size) => {
    const matrix = qrMatrix(text);
    expect(matrix).toHaveLength(size);
    matrix.forEach(row => expect(row).toHaveLength(size));
});

it('draws the three finder patterns and the timing lines', () => {
    const m = qrMatrix('https://t.me/frontdesk_ava_bot?start=avl_fixture');
    const n = m.length;
    const finder = (x0: number, y0: number) => {
        for (let y = 0; y < 7; y++) for (let x = 0; x < 7; x++) {
            const ring = Math.max(Math.abs(x - 3), Math.abs(y - 3));
            expect(m[y0 + y][x0 + x]).toBe(ring !== 2);
        }
    };
    finder(0, 0); finder(n - 7, 0); finder(0, n - 7);
    for (let i = 8; i < n - 8; i++) { expect(m[6][i]).toBe(i % 2 === 0); expect(m[i][6]).toBe(i % 2 === 0); }
    expect(m[n - 8][8]).toBe(true); // dark module
});

it('is deterministic and refuses text that does not fit', () => {
    expect(qrMatrix('AVA-4K7Q')).toEqual(qrMatrix('AVA-4K7Q'));
    expect(() => qrMatrix('x'.repeat(400))).toThrow(/too long/);
});
