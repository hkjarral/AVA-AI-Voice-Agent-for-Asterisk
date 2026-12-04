import { readFileSync } from 'node:fs';
import { expect, it } from 'vitest';
import { actionCopy, reasonCopy } from './presentation';

it('gives every canonical report reason and action fixed operator copy', () => {
    const source = readFileSync(new URL('../../../../../cli/internal/prepare8/report.py', import.meta.url), 'utf8');
    const reasons = source.split('REASONS = {')[1].split('COUNT_FIELDS =')[0];
    const matches = Array.from(reasons.matchAll(/'([a-z_]+)': \('[a-z_]+'/g), match => match[1]);
    expect(matches.length).toBeGreaterThan(30);
    for (const reason of matches) expect(reasonCopy[reason], reason).toBeTruthy();
    for (const match of reasons.matchAll(/\('(?:pass|fail|attention|not_observed)', \(([^)]*)\)\)/g))
        for (const action of match[1].matchAll(/'([a-z_]+)'/g)) expect(actionCopy[action[1]], action[1]).toBeTruthy();
});
