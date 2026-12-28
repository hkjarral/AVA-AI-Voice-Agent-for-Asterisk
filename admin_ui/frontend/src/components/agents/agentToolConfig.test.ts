import { describe, expect, it } from 'vitest';

import { parseAgentConfig, serializeAgentConfig, validCallerLanguages, isToolChecked, toggleTool } from './agentToolConfig';

describe('Calendly appointment policy matches runtime defaults', () => {
    it('shows and preserves inherited access when no policy is stored', () => {
        const state = parseAgentConfig({ tools_json: JSON.stringify(['calendly_calendar']) });
        expect(state.calendlyPolicy).toBe('inherit');
        expect(serializeAgentConfig(state).tool_configs_json).toBeNull();
        expect(parseAgentConfig(serializeAgentConfig(state)).calendlyPolicy).toBe('inherit');
    });

    it('keeps selected-empty access across tool disable, save, reopen and re-enable', () => {
        const state = parseAgentConfig({ tools_json: JSON.stringify(['calendly_calendar']),
            tool_configs_json: JSON.stringify({ calendly_calendar: { appointment_policy: 'selected', appointment_keys: [] } }) });
        state.inCallTools = [];
        const reopened = parseAgentConfig(serializeAgentConfig(state));
        expect(reopened.calendlyPolicy).toBe('selected');
        reopened.inCallTools = ['calendly_calendar'];
        const enabled = parseAgentConfig(serializeAgentConfig(reopened));
        expect(enabled.calendlyPolicy).toBe('selected');
        expect(enabled.calendlyKeys).toEqual([]);
    });

    it.each(['none', 'selected'])('preserves explicit %s denial instead of inheriting', policy => {
        const state = parseAgentConfig({ tools_json: JSON.stringify(['calendly_calendar']),
            tool_configs_json: JSON.stringify({ calendly_calendar: { appointment_policy: policy, appointment_keys: [] } }) });
        expect(state.calendlyPolicy).toBe(policy);
        expect(state.calendlyKeys).toEqual([]);
        expect(JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}').calendly_calendar)
            .toEqual({ appointment_policy: policy, appointment_keys: [] });
    });
});


describe('per-agent hangup marker policy', () => {
    it('round-trips an extend policy through the first-class column', () => {
        const state = parseAgentConfig({
            provider: 'local',
            hangup_policy_json: JSON.stringify({ strategy: 'extend', end_call: ['да', 'нет'] }),
        });
        expect(state.hangupMarkerStrategy).toBe('extend');
        expect(state.hangupEndCallMarkers).toEqual(['да', 'нет']);
        expect(JSON.parse(serializeAgentConfig(state).hangup_policy_json || '{}')).toEqual({
            strategy: 'extend', end_call: ['да', 'нет'],
        });
    });

    it('omits inherited markers for backward compatibility', () => {
        const state = parseAgentConfig({ provider: 'local' });
        expect(state.hangupMarkerStrategy).toBe('inherit');
        expect(state.hangupEndCallMarkers).toEqual([]);
        expect(serializeAgentConfig(state).hangup_policy_json).toBeNull();
    });

    it('trims, de-duplicates, and removes blank marker rows before saving', () => {
        const state = parseAgentConfig({ provider: 'local' });
        state.hangupMarkerStrategy = 'replace';
        state.hangupEndCallMarkers = [' да ', '', 'нет', 'да'];
        expect(JSON.parse(serializeAgentConfig(state).hangup_policy_json || '{}')).toEqual({
            strategy: 'replace', end_call: ['да', 'нет'],
        });
    });
});


describe('per-agent no-input configuration', () => {
    it('round-trips no_input overrides without clobbering unknown extra fields', () => {
        const state = parseAgentConfig({
            provider: 'openai_realtime',
            extra_json: JSON.stringify({
                no_input: {
                    enabled: true,
                    outbound_enabled: true,
                    initial_timeout_sec: 45,
                },
                customer_metadata: { region: 'west' },
            }),
        });

        expect(state.noInput).toEqual({
            enabled: true,
            outbound_enabled: true,
            initial_timeout_sec: 45,
        });

        const serialized = serializeAgentConfig(state);
        const extra = JSON.parse(serialized.extra_json || '{}');
        expect(extra.no_input).toEqual(state.noInput);
        expect(extra.customer_metadata).toEqual({ region: 'west' });
    });

    it('omits an empty override so the agent inherits global inbound defaults', () => {
        const state = parseAgentConfig({ provider: 'deepgram' });
        const serialized = serializeAgentConfig(state);
        expect(serialized.extra_json).toBeNull();
    });

    it('drops invalid known overrides before persistence', () => {
        const state = parseAgentConfig({
            provider: 'openai_realtime',
            extra_json: JSON.stringify({
                no_input: {
                    enabled: 'false',
                    initial_timeout_sec: null,
                    grace_timeout_sec: 5000,
                    max_check_ins: 1.5,
                    final_message: '   ',
                    future_option: 'preserved',
                },
            }),
        });

        state.noInput.initial_timeout_sec = Number.NaN;
        const serialized = serializeAgentConfig(state);
        const extra = JSON.parse(serialized.extra_json || '{}');
        expect(extra.no_input).toEqual({ future_option: 'preserved' });
    });

    it('drops prototype-pollution keys from unknown no_input passthrough', () => {
        const state = parseAgentConfig({
            provider: 'openai_realtime',
            extra_json: '{"no_input":{"__proto__":{"polluted":true},"constructor":{"polluted":true},"prototype":{"polluted":true},"future_option":"preserved"}}',
        });

        const serialized = serializeAgentConfig(state);
        const extra = JSON.parse(serialized.extra_json || '{}');
        expect(extra.no_input).toEqual({ future_option: 'preserved' });
        expect((Object.prototype as { polluted?: boolean }).polluted).toBeUndefined();
    });
});

describe('per-agent connection audio configuration', () => {
    it('round-trips the caller-only media URI through extra_json', () => {
        const state = parseAgentConfig({
            provider: 'google_live',
            extra_json: JSON.stringify({
                connection_audio: 'tone:ring;tonezone=fr',
                customer_metadata: { region: 'west' },
            }),
        });

        expect(state.connectionAudio).toBe('tone:ring;tonezone=fr');

        const serialized = serializeAgentConfig(state);
        const extra = JSON.parse(serialized.extra_json || '{}');
        expect(extra.connection_audio).toBe('tone:ring;tonezone=fr');
        expect(extra.customer_metadata).toEqual({ region: 'west' });
    });

    it('omits connection_audio when ringback is disabled', () => {
        const state = parseAgentConfig({ provider: 'openai_realtime' });
        state.connectionAudio = '';

        const serialized = serializeAgentConfig(state);
        expect(serialized.extra_json).toBeNull();
    });
});

describe('per-agent transfer destination policy', () => {
    it('round-trips selected destination keys through the first-class column', () => {
        const state = parseAgentConfig({
            provider: 'openai_realtime',
            tool_configs_json: JSON.stringify({
                transfer: { destination_policy: 'selected', destination_keys: ['sales', 'support'] },
            }),
        });
        expect(state.transferDestinationPolicy).toBe('selected');
        expect(state.transferDestinationKeys).toEqual(['sales', 'support']);
        expect(JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}')).toEqual({
            transfer: { destination_policy: 'selected', destination_keys: ['sales', 'support'] },
        });
    });

    it('omits inherited policy for backward compatibility', () => {
        const state = parseAgentConfig({ provider: 'deepgram' });
        expect(state.transferDestinationPolicy).toBe('inherit');
        expect(serializeAgentConfig(state).tool_configs_json).toBeNull();
    });

    it('stores selected-with-empty as an explicit fail-closed policy', () => {
        const state = parseAgentConfig({ provider: 'deepgram' });
        state.transferDestinationPolicy = 'selected';
        state.transferDestinationKeys = [];
        const stored = JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}');
        expect(stored.transfer).toEqual({ destination_policy: 'selected', destination_keys: [] });
    });
});

describe('per-agent calendar and voicemail resource policies', () => {
    it('round-trips Google, Microsoft, and voicemail assignments together', () => {
        const state = parseAgentConfig({
            provider: 'openai_realtime',
            tool_configs_json: JSON.stringify({
                google_calendar: {
                    calendar_policy: 'selected',
                    calendar_keys: ['sales'],
                },
                microsoft_calendar: {
                    account_policy: 'selected',
                    account_keys: ['dispatch'],
                },
                voicemail: {
                    mailbox_policy: 'selected',
                    mailbox_key: 'support',
                },
            }),
        });

        expect(state.googleCalendarKeys).toEqual(['sales']);
        expect(state.microsoftAccountKeys).toEqual(['dispatch']);
        expect(state.voicemailMailboxKey).toBe('support');

        expect(JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}')).toEqual({
            google_calendar: {
                calendar_policy: 'selected',
                calendar_keys: ['sales'],
            },
            microsoft_calendar: {
                account_policy: 'selected',
                account_keys: ['dispatch'],
            },
            voicemail: {
                mailbox_policy: 'selected',
                mailbox_key: 'support',
            },
        });
    });

    it('preserves an inherited transfer policy while storing calendar denial', () => {
        const state = parseAgentConfig({ provider: 'deepgram' });
        state.googleCalendarPolicy = 'none';
        const stored = JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}');
        expect(stored).toEqual({
            google_calendar: { calendar_policy: 'none', calendar_keys: [] },
        });
    });

    it('preserves invalid saved policies so editing cannot silently broaden access', () => {
        const state = parseAgentConfig({
            provider: 'openai_realtime',
            tool_configs_json: JSON.stringify({
                transfer: { destination_policy: 'future_policy', destination_keys: ['sales'] },
                google_calendar: { calendar_policy: 'future_policy', calendar_keys: ['private'] },
                voicemail: { mailbox_policy: 'future_policy', mailbox_key: 'executive' },
            }),
        });

        expect(state.transferDestinationPolicy).toBe('future_policy');
        const stored = JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}');
        expect(stored.transfer).toEqual({
            destination_policy: 'future_policy', destination_keys: ['sales'],
        });
        expect(stored.google_calendar).toEqual({
            calendar_policy: 'future_policy', calendar_keys: ['private'],
        });
        expect(stored.voicemail).toEqual({
            mailbox_policy: 'future_policy', mailbox_key: 'executive',
        });
    });
});

describe('A2A assignment', () => {
    it('stores new A2A access in tools_json and preserves inline HTTP configuration', () => {
        const state = parseAgentConfig({tools_json: JSON.stringify(['hangup_call']), extra_json: JSON.stringify({in_call_http_tools: {inline_lookup: {url: 'https://example.com'}}})});
        const tool = {name: 'delegate', phase: 'in_call', source: 'a2a'};
        const selected = toggleTool(state, tool);
        expect(isToolChecked(selected, tool)).toBe(true);
        const saved = serializeAgentConfig(selected);
        expect(JSON.parse(saved.tools_json || '[]')).toEqual(['hangup_call', 'delegate']);
        expect(JSON.parse(saved.extra_json || '{}').in_call_http_tools).toEqual({inline_lookup: {url: 'https://example.com'}});
    });

    it('shows and revokes older A2A selections from either list without disturbing HTTP tools', () => {
        const tool = {name: 'delegate', phase: 'in_call', source: 'a2a'};
        const state = parseAgentConfig({tools_json: JSON.stringify(['delegate', 'hangup_call']), extra_json: JSON.stringify({in_call_http_tools: ['delegate', 'lookup']})});
        expect(isToolChecked(state, tool)).toBe(true);
        const revoked = toggleTool(state, tool);
        expect(isToolChecked(revoked, tool)).toBe(false);
        expect(revoked.inCallTools).toEqual(['hangup_call']);
        expect(revoked.inCallHttpTools).toEqual(['lookup']);
        const selected = toggleTool(revoked, tool);
        expect(selected.inCallTools).toEqual(['hangup_call', 'delegate']);
        expect(selected.inCallHttpTools).toEqual(['lookup']);
    });
});

it.each(['tools_json', 'extra_json', 'mcp_json', 'tool_configs_json', 'hangup_policy_json'] as const)(
    'keeps the opaque %s field when another setting is saved and reloaded', (column) => {
        const opaque = JSON.stringify({ __ava_stored_json__: '«secret:signed-synthetic-marker»' });
        const form = parseAgentConfig({ [column]: opaque, provider: 'local' });
        form.backgroundMusic = column === 'extra_json' ? '' : 'office';
        const saved = serializeAgentConfig(form);
        expect(saved[column]).toBe(opaque);
        expect(serializeAgentConfig(parseAgentConfig(saved))[column]).toBe(opaque);
    }
);

it('preserves a reconciled legacy tool map while editing another field', () => {
    const original = '{"send_email_summary":{"enabled":true}}';
    const form = parseAgentConfig({ tools_json: original });
    expect(form.inCallTools).toEqual(['send_email_summary']);
    form.backgroundMusic = 'lobby';
    expect(serializeAgentConfig(form).tools_json).toBe(original);
    form.inCallTools = [];
    expect(serializeAgentConfig(form).tools_json).toBe('[]');
    form.inCallTools = ['send_email_summary', 'transfer'];
    expect(JSON.parse(serializeAgentConfig(form).tools_json!)).toEqual({ send_email_summary: { enabled: true }, transfer: {} });
    form.inCallTools = ['transfer'];
    expect(serializeAgentConfig(form).tools_json).toBe('["transfer"]');
});

it('retains opaque resource restrictions across partial form changes', () => {
    const stored = JSON.stringify({ __ava_stored_json__: '«secret:signed-synthetic-marker»' });
    const form = parseAgentConfig({ tool_configs_json: stored });
    form.googleCalendarPolicy = 'selected';
    form.googleCalendarKeys = ['example'];
    expect(serializeAgentConfig(form).tool_configs_json).toBe(stored);
});


it('preserves unedited completion extensions beside knowledge and future tool policy', () => {
    const policies = {hangup_call:{default_next_step:'menu',destination_keys:['menu'],future_policy:{deny:['secret']}},search_knowledge:{folders:['Desk']},future_tool:{opaque:true}};
    const state=parseAgentConfig({tool_configs_json:JSON.stringify(policies)});
    state.backgroundMusic='lobby';
    expect(JSON.parse(serializeAgentConfig(state).tool_configs_json!)).toEqual(policies);
});

describe('unticking a tool drops its stale resource scope', () => {
    const tool = (name: string) => ({ name, phase: 'in_call', source: 'builtin' });
    it('removes the Google Calendar scope and restores inherit when ticked again', () => {
        let state = parseAgentConfig({ tools_json: JSON.stringify(['google_calendar']),
            tool_configs_json: JSON.stringify({ google_calendar: { calendar_policy: 'selected', calendar_keys: ['sales'] } }) });
        state = toggleTool(state, tool('google_calendar'));
        expect(isToolChecked(state, tool('google_calendar'))).toBe(false);
        expect(serializeAgentConfig(state).tool_configs_json).toBeNull();
        state = toggleTool(state, tool('google_calendar'));
        expect(state.googleCalendarPolicy).toBe('inherit');
        expect(serializeAgentConfig(state).tool_configs_json).toBeNull();
    });

    it.each([
        ['microsoft_calendar', { microsoft_calendar: { account_policy: 'selected', account_keys: ['desk'] } }],
        ['calendly_calendar', { calendly_calendar: { appointment_policy: 'none', appointment_keys: [] } }],
        ['leave_voicemail', { voicemail: { mailbox_policy: 'selected', mailbox_key: 'support' } }],
        ['blind_transfer', { transfer: { destination_policy: 'selected', destination_keys: ['front desk'] } }],
    ])('removes the %s scope', (name, configs) => {
        const state = toggleTool(parseAgentConfig({ tools_json: JSON.stringify([name, 'hangup_call']),
            tool_configs_json: JSON.stringify(configs) }), tool(name));
        expect(serializeAgentConfig(state).tool_configs_json).toBeNull();
    });

    it('keeps the transfer scope while another transfer tool stays ticked', () => {
        const state = toggleTool(parseAgentConfig({ tools_json: JSON.stringify(['blind_transfer', 'attended_transfer']),
            tool_configs_json: JSON.stringify({ transfer: { destination_policy: 'selected', destination_keys: ['desk'] } }) }),
        tool('blind_transfer'));
        expect(JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}').transfer)
            .toEqual({ destination_policy: 'selected', destination_keys: ['desk'] });
    });

    it('keeps unrelated scopes when another tool is unticked', () => {
        const state = toggleTool(parseAgentConfig({ tools_json: JSON.stringify(['google_calendar', 'hangup_call']),
            tool_configs_json: JSON.stringify({ google_calendar: { calendar_policy: 'none', calendar_keys: [] } }) }),
        tool('hangup_call'));
        expect(JSON.parse(serializeAgentConfig(state).tool_configs_json || '{}'))
            .toEqual({ google_calendar: { calendar_policy: 'none', calendar_keys: [] } });
    });
});

describe('Caller transcription hints', () => {
    it('bounds distinct language hints at the portable file limit', () => {
        const hints = Array.from({length: 250}, (_, i) => 'en-' + String(i).padStart(3, '0'));
        expect(validCallerLanguages([...hints, 'EN-001'].join(','))).toBe(true);
        expect(validCallerLanguages([...hints, 'en-250'].join(','))).toBe(false);
    });

    it('leaves malformed restored hints untouched on unrelated saves until explicitly repaired', () => {
        for (const raw of [['en,ru'], ['uk_UA'], 'en', ['en', 4], ['']]) {
            const state = parseAgentConfig({extra_json: JSON.stringify({input_language_codes: raw})});
            expect(validCallerLanguages(state.inputLanguageCodes)).toBe(false);
            state.backgroundMusic = 'lobby';
            expect(JSON.parse(serializeAgentConfig(state).extra_json!).input_language_codes).toEqual(raw);
            state.inputLanguageCodes = 'uk-UA';
            expect(JSON.parse(serializeAgentConfig(state).extra_json!).input_language_codes).toEqual(['uk-UA']);
        }
    });

    it('round trips, deduplicates and clears hints without disturbing unknown settings', () => {
        const agent = { extra_json: '{"future":true,"input_language_codes":["uk-UA","ru-RU"]}' };
        const state = parseAgentConfig(agent);
        expect(state.inputLanguageCodes).toBe('uk-UA, ru-RU');
        state.inputLanguageCodes = ' uk-UA, UK-ua, zh-Hant-TW, es-419, en ';
        expect(validCallerLanguages(state.inputLanguageCodes)).toBe(true);
        expect(JSON.parse(serializeAgentConfig(state).extra_json!)).toEqual({
            future: true, input_language_codes: ['uk-UA', 'zh-Hant-TW', 'es-419', 'en'],
        });
        state.inputLanguageCodes = ' ';
        expect(JSON.parse(serializeAgentConfig(state).extra_json!)).toEqual({future: true});
    });

    it.each(['uk_UA', 'en,', 'en,,ru', 'en-1234-AB', 'uk-UA;ru-RU'])('rejects %s', value => {
        expect(validCallerLanguages(value)).toBe(false);
    });
});
