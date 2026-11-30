/**
 * Minimal QR Code encoder (byte mode, error correction level M, versions 1–10), for short links shown on screen.
 * Follows ISO/IEC 18004 as in Project Nayuki's reference implementation; no network or image services involved.
 */
const ECC_PER_BLOCK = [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26];
const NUM_BLOCKS = [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5];
const FORMAT_M = 0; // level M format bits value

function rawModules(ver: number) {
    let result = (16 * ver + 128) * ver + 64;
    if (ver >= 2) {
        const align = Math.floor(ver / 7) + 2;
        result -= (25 * align - 10) * align - 55;
        if (ver >= 7) result -= 36;
    }
    return result;
}
const dataCodewords = (ver: number) => Math.floor(rawModules(ver) / 8) - ECC_PER_BLOCK[ver] * NUM_BLOCKS[ver];

function multiply(x: number, y: number) {
    let z = 0;
    for (let i = 7; i >= 0; i--) {
        z = (z << 1) ^ ((z >>> 7) * 0x11d);
        z ^= ((y >>> i) & 1) * x;
    }
    return z;
}
function divisor(degree: number) {
    const result = new Array<number>(degree).fill(0);
    result[degree - 1] = 1;
    let root = 1;
    for (let i = 0; i < degree; i++) {
        for (let j = 0; j < result.length; j++) {
            result[j] = multiply(result[j], root);
            if (j + 1 < result.length) result[j] ^= result[j + 1];
        }
        root = multiply(root, 0x02);
    }
    return result;
}
function remainder(data: number[], div: number[]) {
    const result = div.map(() => 0);
    for (const b of data) {
        const factor = b ^ (result.shift() as number);
        result.push(0);
        div.forEach((coef, i) => { result[i] ^= multiply(coef, factor); });
    }
    return result;
}

function alignmentPositions(ver: number) {
    if (ver === 1) return [];
    const count = Math.floor(ver / 7) + 2;
    const step = Math.floor((ver * 8 + count * 3 + 5) / (count * 4 - 4)) * 2;
    const result = [6];
    for (let pos = ver * 4 + 10; result.length < count; pos -= step) result.splice(1, 0, pos);
    return result;
}

/** Encode text as a square matrix of dark (true) and light modules. Throws when the text is too long. */
export function qrMatrix(text: string): boolean[][] {
    const bytes = Array.from(new TextEncoder().encode(text));
    let ver = 1;
    for (; ver <= 10; ver++) {
        const bits = 4 + (ver < 10 ? 8 : 16) + bytes.length * 8;
        if (bits <= dataCodewords(ver) * 8) break;
    }
    if (ver > 10) throw new Error('Text too long for this QR encoder');

    // Data bits.
    const bits: number[] = [];
    const put = (value: number, length: number) => { for (let i = length - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
    put(0b0100, 4);
    put(bytes.length, ver < 10 ? 8 : 16);
    bytes.forEach(b => put(b, 8));
    const capacity = dataCodewords(ver) * 8;
    put(0, Math.min(4, capacity - bits.length));
    put(0, (8 - (bits.length % 8)) % 8);
    for (let pad = 0xec; bits.length < capacity; pad ^= 0xec ^ 0x11) put(pad, 8);
    const data: number[] = [];
    for (let i = 0; i < bits.length; i += 8) data.push(parseInt(bits.slice(i, i + 8).join(''), 2));

    // Error correction and interleaving.
    const numBlocks = NUM_BLOCKS[ver], eccLen = ECC_PER_BLOCK[ver];
    const rawCodewords = Math.floor(rawModules(ver) / 8);
    const numShort = numBlocks - (rawCodewords % numBlocks);
    const shortLen = Math.floor(rawCodewords / numBlocks);
    const div = divisor(eccLen);
    const blocks: number[][] = [];
    for (let i = 0, k = 0; i < numBlocks; i++) {
        const chunk = data.slice(k, k + shortLen - eccLen + (i < numShort ? 0 : 1));
        k += chunk.length;
        const ecc = remainder(chunk, div);
        if (i < numShort) chunk.push(0);
        blocks.push(chunk.concat(ecc));
    }
    const codewords: number[] = [];
    for (let i = 0; i < blocks[0].length; i++) blocks.forEach((block, j) => { if (i !== shortLen - eccLen || j >= numShort) codewords.push(block[i]); });

    // Function patterns.
    const size = ver * 4 + 17;
    const modules = Array.from({length: size}, () => new Array<boolean>(size).fill(false));
    const fixed = Array.from({length: size}, () => new Array<boolean>(size).fill(false));
    const set = (x: number, y: number, dark: boolean) => { modules[y][x] = dark; fixed[y][x] = true; };
    for (let i = 0; i < size; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    const finder = (cx: number, cy: number) => {
        for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
            const d = Math.max(Math.abs(dx), Math.abs(dy)), x = cx + dx, y = cy + dy;
            if (x >= 0 && x < size && y >= 0 && y < size) set(x, y, d !== 2 && d !== 4);
        }
    };
    finder(3, 3); finder(size - 4, 3); finder(3, size - 4);
    const align = alignmentPositions(ver);
    align.forEach((ay, i) => align.forEach((ax, j) => {
        if ((i === 0 && j === 0) || (i === 0 && j === align.length - 1) || (i === align.length - 1 && j === 0)) return;
        for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) set(ax + dx, ay + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
    }));
    const drawFormat = (mask: number) => {
        const value = (FORMAT_M << 3) | mask;
        let rem = value;
        for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
        const format = ((value << 10) | rem) ^ 0x5412;
        const bit = (i: number) => ((format >>> i) & 1) !== 0;
        for (let i = 0; i <= 5; i++) set(8, i, bit(i));
        set(8, 7, bit(6)); set(8, 8, bit(7)); set(7, 8, bit(8));
        for (let i = 9; i < 15; i++) set(14 - i, 8, bit(i));
        for (let i = 0; i < 8; i++) set(size - 1 - i, 8, bit(i));
        for (let i = 8; i < 15; i++) set(8, size - 15 + i, bit(i));
        set(8, size - 8, true);
    };
    drawFormat(0);
    if (ver >= 7) {
        let rem = ver;
        for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
        const version = (ver << 12) | rem;
        for (let i = 0; i < 18; i++) {
            const dark = ((version >>> i) & 1) !== 0, a = size - 11 + (i % 3), b = Math.floor(i / 3);
            set(a, b, dark); set(b, a, dark);
        }
    }

    // Codewords in the zigzag order.
    let index = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
        if (right === 6) right = 5;
        for (let vert = 0; vert < size; vert++) for (let j = 0; j < 2; j++) {
            const x = right - j, upward = ((right + 1) & 2) === 0, y = upward ? size - 1 - vert : vert;
            if (!fixed[y][x] && index < codewords.length * 8) {
                modules[y][x] = ((codewords[index >>> 3] >>> (7 - (index & 7))) & 1) !== 0;
                index++;
            }
        }
    }

    // Masking: choose the mask with the lowest penalty.
    const maskFns = [
        (x: number, y: number) => (x + y) % 2 === 0, (_x: number, y: number) => y % 2 === 0, (x: number) => x % 3 === 0,
        (x: number, y: number) => (x + y) % 3 === 0, (x: number, y: number) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
        (x: number, y: number) => ((x * y) % 2) + ((x * y) % 3) === 0, (x: number, y: number) => (((x * y) % 2) + ((x * y) % 3)) % 2 === 0,
        (x: number, y: number) => (((x + y) % 2) + ((x * y) % 3)) % 2 === 0,
    ];
    const applyMask = (mask: number) => {
        for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (!fixed[y][x] && maskFns[mask](x, y)) modules[y][x] = !modules[y][x];
    };
    const penalty = () => {
        let score = 0;
        const lines = (get: (a: number, b: number) => boolean) => {
            for (let a = 0; a < size; a++) {
                let run = 1;
                const row: boolean[] = [];
                for (let b = 0; b < size; b++) {
                    row.push(get(a, b));
                    if (b > 0 && row[b] === row[b - 1]) { run++; if (run === 5) score += 3; else if (run > 5) score++; } else run = 1;
                }
                const s = row.map(v => (v ? '1' : '0')).join('');
                score += 40 * ((s.match(/(?=10111010000|00001011101)/g) ?? []).length);
            }
        };
        lines((y, x) => modules[y][x]);
        lines((x, y) => modules[y][x]);
        for (let y = 0; y < size - 1; y++) for (let x = 0; x < size - 1; x++) {
            const c = modules[y][x];
            if (c === modules[y][x + 1] && c === modules[y + 1][x] && c === modules[y + 1][x + 1]) score += 3;
        }
        const dark = modules.reduce((sum, row) => sum + row.filter(Boolean).length, 0);
        score += Math.floor(Math.abs(dark * 20 - size * size * 10) / (size * size)) * 10;
        return score;
    };
    let best = 0, bestScore = Infinity;
    for (let mask = 0; mask < 8; mask++) {
        applyMask(mask); drawFormat(mask);
        const score = penalty();
        if (score < bestScore) { best = mask; bestScore = score; }
        applyMask(mask);
    }
    applyMask(best); drawFormat(best);
    return modules;
}
