import { describe, expect, it } from 'vitest';

import { schedulingForecast, type CampaignSummary } from './CallSchedulingPage';
import { buildCampaignEditPayload } from '../utils/outboundCampaign';

describe('buildCampaignEditPayload', () => {
    it('preserves legacy routing when the Agent selector is unchanged', () => {
        const payload = buildCampaignEditPayload(
            { name: 'Renamed campaign', default_context: 'legacy_sales' },
            'legacy_sales'
        );

        expect(payload).not.toHaveProperty('agent_routing_method');
    });

    it('preserves legacy routing for a partial edit without an Agent selector', () => {
        const payload = buildCampaignEditPayload(
            { name: 'Renamed campaign' },
            'legacy_sales'
        );

        expect(payload).not.toHaveProperty('agent_routing_method');
    });

    it('marks a changed Agent selector as canonical AI_AGENT routing', () => {
        const payload = buildCampaignEditPayload(
            { name: 'Campaign', default_context: 'sales' },
            'legacy_sales'
        );

        expect(payload.agent_routing_method).toBe('ai_agent');
    });
});

const summary: CampaignSummary = {
    generated_at: '2026-11-28T12:00:00Z', timezone: 'UTC', status: 'running',
    today: { dialed: 12, reached: 5, voicemail: 2, failed: 1 },
    pace: { per_hour: 12, window: '09:00–22:00', in_window_now: true, next_dial_at: '2026-11-28T12:00:05Z', remaining_window_minutes: 300, next_window_starts_at: null },
    totals: { leads_total: 20, pending: 6, leased: 0, in_call: 0, done: 10, attention: 4 },
    attention: { total: 4, by_category: { dial_error: 2, consent_declined: 1, unreachable: 1 } },
};
describe('scheduling forecast contract', () => {
    const now = new Date('2026-11-28T12:00:00Z');
    it('computes a selected-campaign estimate and next dial countdown', () => {
        const result = schedulingForecast(summary, now);
        expect(result.nextDialSeconds).toBe(5);
        expect(result.projectedCampaignFinish?.toISOString()).toBe('2026-11-28T12:30:00.000Z');
        expect(result.completedPercent).toBe(50);
    });
    it('does not project through closed windows or with no observed pace', () => {
        expect(schedulingForecast({ ...summary, pace: { ...summary.pace, in_window_now: false, next_dial_at: null } }, now).projectedCampaignFinish).toBeNull();
        expect(schedulingForecast({ ...summary, pace: { ...summary.pace, per_hour: 0 } }, now).projectedCampaignFinish).toBeNull();
        expect(schedulingForecast({ ...summary, pace: { ...summary.pace, remaining_window_minutes: 10 } }, now).projectedCampaignFinish).toBeNull();
    });
    it('represents paused next-dial as unavailable and clamps elapsed countdowns', () => {
        expect(schedulingForecast({ ...summary, pace: { ...summary.pace, next_dial_at: null } }, now).nextDialSeconds).toBeNull();
        expect(schedulingForecast(summary, new Date('2026-11-28T12:01:00Z')).nextDialSeconds).toBe(0);
    });
});
