import axios from 'axios';
import { vi } from 'vitest';

/** Test-only axios router: `'GET /api/x'` → value, function of (body|config) or thrown `fail(...)`. */
type Handler = unknown | ((input: unknown) => unknown);
export type Table = Record<string, Handler>;
export const fail = (status: number, detail?: string) => ({isAxiosError: true, response: {status, data: {detail}}});
const isFailure = (value: unknown) => !!value && typeof value === 'object' && (value as {isAxiosError?: boolean}).isAxiosError === true;

export function routes(table: Table) {
    const calls: {method: string; url: string; body: unknown}[] = [];
    const respond = (method: string) => async (url: string, a?: unknown) => {
        calls.push({method, url, body: method === 'GET' || method === 'DELETE' ? undefined : a});
        const key = method + ' ' + url;
        if (!(key in table)) return {data: null};
        const handler = table[key];
        const value = typeof handler === 'function' ? await (handler as (input: unknown) => unknown)(a) : handler;
        if (isFailure(value)) throw value;
        return {data: value};
    };
    vi.mocked(axios.isAxiosError).mockImplementation(isFailure as never);
    vi.mocked(axios.get).mockImplementation(respond('GET') as never);
    vi.mocked(axios.post).mockImplementation(respond('POST') as never);
    vi.mocked(axios.put).mockImplementation(respond('PUT') as never);
    vi.mocked(axios.patch).mockImplementation(respond('PATCH') as never);
    vi.mocked(axios.delete).mockImplementation(respond('DELETE') as never);
    return {
        calls,
        sent: (method: string, url: string) => calls.filter(call => call.method === method && call.url === url).map(call => call.body),
    };
}

const native = {enabled: false, generation: 4, installation_epoch: null, proactive: false, channel_state: 'disabled', template_verified: false};
export type FakeStatus = Record<string, unknown> & {channels: Record<'slack' | 'whatsapp', Record<string, unknown>>};
/** A bot status with no channel installed yet. */
export const freshStatus = (change: Record<string, unknown> = {}): FakeStatus => ({
    installation_epoch: null, generation: 1, enabled: false, telegram_token_set: false, license_key_set: false,
    install_id: 'fixture', core_version: 'fixture', telegram_username: null, channel_state: 'stopped', last_error: null,
    first_connected_at: null, exchange_count: 0, my_exchange_count: 0, my_test_exchange_count: 0, activity_today: 0, last_seen_at: null,
    license_state: 'trial', days_remaining: 30, warn: false,
    channels: {slack: {...native}, whatsapp: {...native}}, ...change,
});
export const nativeStatus = native;
