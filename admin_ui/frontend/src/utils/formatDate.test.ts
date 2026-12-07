import { expect, it } from 'vitest';
import { formatAgo, formatClockDuration, formatDateHuman, formatWeekRange } from './formatDate';

it('formats a day as "3 Oct 2026" and never returns a raw ISO string', () => {
    expect(formatDateHuman('2026-10-03T12:00:00Z', { utc: true })).toBe('3 Oct 2026');
    expect(formatDateHuman(new Date(2026, 8, 30))).toBe('30 Sep 2026');
    expect(formatDateHuman('not a date')).toBe('');
    expect(formatDateHuman(null)).toBe('');
});

it('formats week ranges compactly within a month, across months and across years', () => {
    expect(formatWeekRange('2026-11-17T00:00:00Z', undefined, { utc: true })).toBe('17–23 Nov');
    expect(formatWeekRange('2026-11-28T00:00:00Z', '2026-12-04T00:00:00Z', { utc: true })).toBe('28 Nov – 4 Dec');
    expect(formatWeekRange('2026-12-29T00:00:00Z', '2027-01-04T00:00:00Z', { utc: true })).toBe('29 Dec 2026 – 4 Jan 2027');
    expect(formatWeekRange('bad')).toBe('');
});

it('formats ages as seconds, minutes, hours and days', () => {
    const now = Date.parse('2026-11-28T12:00:00Z');
    expect(formatAgo('2026-11-28T11:59:52Z', now)).toBe('8s ago');
    expect(formatAgo('2026-11-28T11:55:00Z', now)).toBe('5 min ago');
    expect(formatAgo('2026-11-28T09:00:00Z', now)).toBe('3 h ago');
    expect(formatAgo('2026-11-25T12:00:00Z', now)).toBe('3 d ago');
    expect(formatAgo('2026-11-28T12:00:30Z', now)).toBe('0s ago');
    expect(formatAgo(undefined, now)).toBe('');
});

it('formats call durations as mm:ss and h:mm:ss', () => {
    expect(formatClockDuration(156)).toBe('02:36');
    expect(formatClockDuration(59.6)).toBe('01:00');
    expect(formatClockDuration(3725)).toBe('1:02:05');
    expect(formatClockDuration(0)).toBe('00:00');
});
